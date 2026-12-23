"""Lazy database templates for disposable, module-owned PostgreSQL servers."""
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
from itertools import zip_longest
from uuid import uuid4
from weakref import WeakKeyDictionary

from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.pool import NullPool

from core.schema import migrator, postgres_version


# Each fixture creates exactly one Engine and one server. Neither a reused port
# nor another Engine with a similar URL can inherit its permission or results.
_servers = WeakKeyDictionary()
failures = Counter()


def _pool_listeners(pool):
    # Instance listeners survive dispose(). Class hooks (the runtime census)
    # are installed and removed by conftest around each individual test.
    return tuple(tuple(getattr(pool.dispatch, name).listeners) for name in pool.dispatch._event_names)


def register(engine):
    _servers[engine] = (engine.url, _pool_listeners(engine.pool), {})


@contextmanager
def _admin(engine):
    maintenance = create_engine(engine.url.set(database='template1'), poolclass=NullPool,
                                isolation_level='AUTOCOMMIT')
    try:
        with maintenance.connect() as admin:
            yield admin
    finally:
        maintenance.dispose()


# initdb objects in the pinned PG16 image have OIDs below FirstNormalObjectId.
# Test the indexed OID ranges, even in system namespaces (pg_class includes
# views, indexes and sequences). Empty temp namespaces survive the validators.
_EMPTY = """
SELECT current_setting('server_version_num'), nspowner::regrole::text, nspacl::text
FROM pg_namespace WHERE nspname = 'public'
AND current_database() = 'postgres' AND current_user = 'postgres'
AND current_schema() = 'public'
AND NOT EXISTS (SELECT FROM pg_namespace
                WHERE nspname NOT IN ('public','pg_catalog','information_schema','pg_toast')
                AND nspname !~ '^pg_(toast_)?temp_[0-9]+$')
AND NOT EXISTS (SELECT FROM pg_class WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_type WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_proc WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_operator WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_collation WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_language WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_cast WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_am WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_opclass WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_opfamily WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_conversion WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_ts_config WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_ts_dict WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_ts_parser WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_ts_template WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_statistic_ext WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_transform WHERE oid >= 16384)
AND NOT EXISTS (SELECT FROM pg_extension WHERE oid >= 16384 OR extname <> 'plpgsql')
AND EXISTS (SELECT FROM pg_extension WHERE extname = 'plpgsql')
AND NOT EXISTS (SELECT FROM pg_depend WHERE refclassid = 'pg_namespace'::regclass
                AND refobjid = 'public'::regnamespace)
AND NOT EXISTS (SELECT FROM pg_largeobject_metadata)
AND NOT EXISTS (SELECT FROM pg_default_acl)
AND NOT EXISTS (SELECT FROM pg_event_trigger)
AND NOT EXISTS (SELECT FROM pg_publication)
AND NOT EXISTS (SELECT FROM pg_subscription
                WHERE subdbid = (SELECT oid FROM pg_database WHERE datname = current_database()))
AND NOT EXISTS (SELECT FROM pg_foreign_data_wrapper)
AND NOT EXISTS (SELECT FROM pg_foreign_server)
AND NOT EXISTS (SELECT FROM pg_stat_activity
                WHERE datname = current_database() AND pid <> pg_backend_pid()
                AND backend_type IS DISTINCT FROM 'autovacuum worker')
AND NOT EXISTS (SELECT FROM pg_prepared_xacts WHERE database = current_database())
AND NOT EXISTS (SELECT FROM pg_listening_channels())
AND NOT EXISTS (SELECT FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid() AND granted)
AND NOT EXISTS (SELECT FROM pg_cursors)
AND NOT EXISTS (SELECT FROM pg_settings WHERE source = 'session' AND setting IS DISTINCT FROM reset_val)
"""

# CREATE DATABASE inherits locale, encoding and tablespace, but not the ACL,
# owner, connection limit or database settings. Accept only fixture defaults.
_DATABASES = text("""
SELECT datname, d.oid, datdba, encoding, datcollate, datctype, datlocprovider,
       daticulocale, daticurules, datcollversion, datconnlimit, datacl::text, dattablespace
FROM pg_database d
WHERE datname IN ('postgres', :name)
AND datdba = current_user::regrole AND datconnlimit = -1 AND datacl IS NULL
AND NOT datistemplate AND datallowconn = (datname = 'postgres')
AND NOT EXISTS (SELECT FROM pg_db_role_setting WHERE setdatabase = d.oid)
AND EXISTS (SELECT FROM pg_database t WHERE t.datname = 'template0'
            AND (d.encoding, d.datcollate, d.datctype, d.datlocprovider, d.daticulocale, d.daticurules)
            IS NOT DISTINCT FROM
                (t.encoding, t.datcollate, t.datctype, t.datlocprovider, t.daticulocale, t.daticurules))
""")


def _database_pair(admin, name):
    rows = {row[0]: row[1:] for row in admin.execute(_DATABASES, {'name': name})}
    return rows.get('postgres'), rows.get(name)


def _publish(admin, name):
    # FILE_COPY checkpoints before and after the copy. WAL contains directory
    # copy records instead of another full image of every page on the tmpfs.
    pending = 'odin_build_' + uuid4().hex
    admin.exec_driver_sql(f'CREATE DATABASE {pending} TEMPLATE postgres STRATEGY FILE_COPY ALLOW_CONNECTIONS false')
    try:
        admin.exec_driver_sql(f'ALTER DATABASE {pending} RENAME TO {name}')
    except SQLAlchemyError:
        admin.exec_driver_sql(f'DROP DATABASE {pending}')
        raise


def _replace(admin, name):
    try:
        admin.exec_driver_sql('DROP DATABASE postgres')
    except DBAPIError as exc:
        # A lost connection is not confirmation that the server refused DROP.
        if exc.connection_invalidated or not admin.exec_driver_sql(
                "SELECT 1 FROM pg_database WHERE datname='postgres'").first():
            raise
        return False
    # No fallback from here on. In particular a failed CREATE lost the target.
    admin.exec_driver_sql(f'CREATE DATABASE postgres TEMPLATE {name} STRATEGY FILE_COPY')
    return True


def bootstrap_if_eligible(engine, real, inputs, verify, idle):
    if engine not in _servers:
        return None, False
    url, listeners, results = _servers[engine]
    if engine.url is not url or not idle(engine.pool) or _pool_listeners(engine.pool) != listeners:
        return None, False
    try:
        with engine.connect() as db:
            public = db.exec_driver_sql(_EMPTY).one_or_none()
        if public is None or engine.dialect._has_native_hstore:
            return None, False
        name = 'odin_tpl_' + sha256(repr((inputs, tuple(public))).encode()).hexdigest()[:48]
        with _admin(engine) as admin:
            pristine = admin.exec_driver_sql(
                "SELECT nspowner::regrole::text, nspacl::text FROM pg_namespace WHERE nspname='public'"
            ).one()
            reset = public[1:] == ('postgres', None)
            if not reset and public[1:] != tuple(pristine):
                return None, False
            target, source = _database_pair(admin, name)
            if target is None:
                return None, False
            if source is None:
                if admin.scalar(text('SELECT 1 FROM pg_database WHERE datname=:name'), {'name': name}):
                    return None, False
            elif (source[1:] != target[1:] or name not in results or results[name][0] != source[0]):
                return None, False
    except SQLAlchemyError:
        failures['catalog query failed'] += 1
        return None, False

    if source is None:
        result = real(engine, None)
        if idle(engine.pool):
            engine.dispose()
            try:
                with _admin(engine) as admin:
                    _publish(admin, name)
                    _, source = _database_pair(admin, name)
                    if source is not None:
                        results[name] = source[0], deepcopy(result)
            except SQLAlchemyError:
                failures['template publish failed'] += 1  # The real target is still usable.
        return result, False

    with engine.connect() as db:
        postgres_version.check_postgres_version(db)
    if not idle(engine.pool):
        return None, False
    engine.dispose()
    with _admin(engine) as admin:
        if _database_pair(admin, name) != (target, source) or not _replace(admin, name):
            return None, False
        with engine.begin() as db:
            migrator.acquire_schema_writer_lock(db)
            db.exec_driver_sql('UPDATE odin_schema_migrations SET applied_at=CURRENT_TIMESTAMP')
        from core.filament_evidence_backfill import backfill
        from core.power_target_operations import settle_at_startup
        backfill(engine)
        settle_at_startup(engine)
        engine._odin_power_bootstrapped = True
        result = deepcopy(results[name][1])
        if verify:
            _verify(admin, engine, reset, result, real)
        return result, True


# Compare logical definitions, never the OIDs allocated by independent boots.
# PostgreSQL generates internal FK triggers with OIDs in their names. Their
# definitions are covered by their owning constraints.
_CATALOGS = {
    'schemas': """
        SELECT nspname, nspowner::regrole::text, nspacl::text FROM pg_namespace
        WHERE nspname !~ '^pg_' AND nspname <> 'information_schema' ORDER BY 1""",
    'columns': """
        SELECT c.relname, a.attnum, a.attname, format_type(a.atttypid, a.atttypmod),
               a.attnotnull, pg_get_expr(d.adbin, d.adrelid), a.attidentity, a.attgenerated
        FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
        LEFT JOIN pg_attrdef d ON d.adrelid = c.oid AND d.adnum = a.attnum
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p','v','m','f')
          AND a.attnum > 0 AND NOT a.attisdropped ORDER BY 1,2""",
    'constraints': """
        SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid)
        FROM pg_constraint WHERE connamespace = 'public'::regnamespace ORDER BY 1,2,3""",
    'indexes': """
        SELECT relname, pg_get_indexdef(oid) FROM pg_class
        WHERE relnamespace = 'public'::regnamespace AND relkind IN ('i','I') ORDER BY 1""",
    'enums': """
        SELECT t.typname, e.enumlabel FROM pg_type t LEFT JOIN pg_enum e ON t.oid = e.enumtypid
        WHERE t.typnamespace = 'public'::regnamespace AND t.typtype = 'e'
        ORDER BY t.typname, e.enumsortorder""",
    'functions': """
        SELECT oid::regprocedure::text, pg_get_functiondef(oid) FROM pg_proc
        WHERE pronamespace = 'public'::regnamespace ORDER BY 1""",
    'triggers': """
        SELECT c.relname, t.tgname, t.tgenabled, pg_get_triggerdef(t.oid)
        FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
        WHERE c.relnamespace = 'public'::regnamespace AND NOT t.tgisinternal ORDER BY 1,2""",
    'views': """
        SELECT relname, relkind, pg_get_viewdef(oid) FROM pg_class
        WHERE relnamespace = 'public'::regnamespace AND relkind IN ('v','m') ORDER BY 1""",
    'sequences': """
        SELECT quote_ident(c.relname), s.seqtypid::regtype::text, s.seqstart, s.seqincrement,
               s.seqmax, s.seqmin, s.seqcache, s.seqcycle
        FROM pg_sequence s JOIN pg_class c ON c.oid = s.seqrelid
        WHERE c.relnamespace = 'public'::regnamespace ORDER BY 1""",
    'tables': """
        SELECT quote_ident(c.relname), c.relkind,
               (SELECT string_agg(quote_ident(a.attname), ', ' ORDER BY k.pos)
                FROM pg_constraint p CROSS JOIN LATERAL unnest(p.conkey) WITH ORDINALITY k(num,pos)
                JOIN pg_attribute a ON a.attrelid = p.conrelid AND a.attnum = k.num
                WHERE p.conrelid = c.oid AND p.contype = 'p')
        FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace
        AND c.relkind IN ('r','p','f','m') ORDER BY 1""",
}


def _compare(target, reference, label, sql):
    actual = target.exec_driver_sql(sql).all()
    expected = reference.exec_driver_sql(sql).all()
    if sql == _CATALOGS['schemas']:
        for name, *_ in actual + expected:
            if name != 'public':
                raise AssertionError(f'PostgreSQL verification covers public only, found schema {name!r}')
    for index, (left, right) in enumerate(zip_longest(actual, expected)):
        if left != right:
            raise AssertionError(f'{label}, row {index}: copy={left!r}, real={right!r}')
    return expected


def _verify(admin, engine, reset, result, real):
    name = 'odin_verify_' + uuid4().hex
    admin.exec_driver_sql(f'CREATE DATABASE {name} TEMPLATE template0 STRATEGY FILE_COPY')
    try:
        scratch = create_engine(engine.url.set(database=name))
        try:
            if reset:
                with scratch.begin() as db:
                    db.exec_driver_sql('DROP SCHEMA public CASCADE')
                    db.exec_driver_sql('CREATE SCHEMA public')
            expected = real(scratch)
            with engine.connect() as target, scratch.connect() as reference:
                for label, sql in _CATALOGS.items():
                    rows = _compare(target, reference, label, sql)
                    if label == 'sequences':
                        for sequence, *_ in rows:
                            _compare(target, reference, sequence,
                                     f'SELECT last_value, is_called FROM public.{sequence}')
                    if label == 'tables':
                        for table, _, keys in rows:
                            # Independent transactions have different clock inputs.
                            value = "to_jsonb(t) - 'applied_at'" if table == 'odin_schema_migrations' else 't.*'
                            order = keys or 'row_to_json(t)::text'
                            _compare(target, reference, table, f'SELECT {value} FROM public.{table} t ORDER BY {order}')
            for key in sorted(result.keys() | expected.keys()):
                if key not in result or key not in expected or result[key] != expected[key]:
                    raise AssertionError(f'bootstrap result[{key!r}]: copy={result.get(key)!r}, real={expected.get(key)!r}')
        finally:
            scratch.dispose()
    finally:
        admin.exec_driver_sql(f'DROP DATABASE {name}')
