"""Session-local copy of a real fresh schema for contract fixtures."""
import os
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from copy import deepcopy
from itertools import zip_longest
from pathlib import Path
from threading import Lock

from sqlalchemy import create_engine, event
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool, QueuePool, SingletonThreadPool, StaticPool
from sqlalchemy.schema import CreateIndex, CreateTable

from core import schema
from core.schema import bootstrap, migrator
from tests.test_contracts import _bootstrap_postgres


def _schema_modules():
    helpers = {
        bootstrap.__name__, migrator.__name__, 'core.schema.job_identity_repair',
        'modules.inventory.bootstrap.services', 'modules.inventory.catalogue',
        'modules.inventory.slot_material_repair', 'core.schema.timelapse_publication_bootstrap_validation',
        'core.schema.timelapse_publication_bootstrap_retained',
    }
    return {name: module for name, module in sys.modules.copy().items()
            if name in helpers or name.startswith('core.schema.migrations.')}


def _schema_namespace(module):
    # On a second boot, SQLite reflection of 121's expression index emits
    # warnings in older migrations. Python's warning cache is not a schema input.
    namespace = vars(module).copy()
    namespace.pop('__warningregistry__', None)
    return namespace


def _freeze(value):
    # Freeze every level so in-place edits cannot also change the saved snapshot.
    # Members are counted, so two unequal members that print alike stay two.
    if isinstance(value, dict):
        return type(value), frozenset(Counter((_freeze(k), _freeze(v))
                                              for k, v in value.items()).items())
    if isinstance(value, (set, frozenset)):
        return type(value), frozenset(Counter(map(_freeze, value)).items())
    if isinstance(value, (list, tuple)):
        return type(value), tuple(map(_freeze, value))
    return repr(value)


def _constant_snapshot(value):
    try:
        return _freeze(value)
    except (RecursionError, TypeError):
        # A cycle or an unhashable type: the whole value as text, order included.
        return repr(value)


def _mutable_constants(module):
    # A setitem patch leaves the module binding itself identical.
    return {name: _constant_snapshot(value) for name, value in vars(module).items()
            if name.isupper() and isinstance(value, (dict, list, set, frozenset, tuple))}


def _inputs(dialect=None):
    root = Path(bootstrap.__file__).resolve().parents[2]
    files = bootstrap.migration_files(root) + bootstrap.post_education_migration_files(root)
    # Use the product's ordered SQL discovery, Python source checksums and ORM manifest.
    files.extend((name, Path(sys.modules[name].__file__))
                 for name in sorted(migrator._ALLOWED_PYTHON_MIGRATIONS))
    files.append(('orm_baselines', Path(bootstrap.__file__).with_name('orm_baselines.json')))
    # The product's ORM checksum covers column names. Include the dialect DDL too:
    # an added index or changed column type has the same pinned ORM checksum.
    dialect = dialect or sqlite.dialect()
    tables = bootstrap.Base.metadata.tables.values()
    ddl = tuple(str(CreateTable(table).compile(dialect=dialect)) for table in tables)
    indexes = sorted(str(CreateIndex(index).compile(dialect=dialect)) for table in tables for index in table.indexes)
    fingerprint = (bootstrap._orm_checksum(), ddl, indexes,
                   tuple((name, migrator._checksum(path)) for name, path in files))
    # Reader identities catch monkeypatches but don't belong in a database name.
    return fingerprint, Path.read_bytes, Path.read_text


def _compare(target, reference, sql):
    for index, (actual, expected) in enumerate(zip_longest(target.execute(sql), reference.execute(sql))):
        if actual != expected:
            raise AssertionError(f'{sql}, row {index}: copy={actual!r}, real={expected!r}')


def _verify(target, result, real, timestamp):
    # All migration ledger inserts use SQLite's CURRENT_TIMESTAMP default. Give the
    # independent bootstrap the copy's clock input so its complete rows are comparable.
    engine = create_engine('sqlite://')
    event.listen(engine, 'connect', lambda db, _: db.create_function('current_timestamp', 0, lambda: timestamp))
    try:
        expected = real(engine)
        with closing(engine.raw_connection()) as pooled:
            reference = pooled.driver_connection
            _compare(target, reference, 'SELECT * FROM sqlite_master ORDER BY type, name')
            _compare(target, reference, 'PRAGMA user_version')
            for name, in reference.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
                table = '"' + name.replace('"', '""') + '"'
                columns = list(reference.execute(f'PRAGMA table_info({table})'))
                keys = [row for row in sorted(columns, key=lambda row: row[5]) if row[5]]
                order = ', '.join(str(row[0] + 1) for row in keys or columns)
                _compare(target, reference, f'SELECT * FROM {table} ORDER BY {order}')
                _compare(target, reference, f'PRAGMA foreign_key_list({table})')
                _compare(target, reference, f'PRAGMA index_list({table})')
        for key in sorted(result.keys() | expected.keys()):
            if key not in result or key not in expected or result[key] != expected[key]:
                raise AssertionError(f'bootstrap result[{key!r}]: copy={result.get(key)!r}, real={expected.get(key)!r}')
    finally:
        engine.dispose()


def _ordinary_listeners(engine):
    # HTTP fixtures install these process-wide hooks during the first request.
    # They observe no migration SQL outside their policy contexts. Any extra
    # listener (including one attached to this specific engine) needs real SQL.
    observed = sum(len(getattr(engine.dispatch, name)) for name in engine.dispatch._event_names)
    if not observed:
        return True
    known = 0
    guard = sys.modules.get('core.credential_write_guard')
    if guard:
        if guard.request_is_noninteractive():
            return False
        known += event.contains(Engine, 'before_cursor_execute', guard._before_cursor_execute)
    fleet = sys.modules.get('core.license_lock')
    if fleet:
        if fleet.enabled():
            return False
        for name, handler in [('before_cursor_execute', fleet._before_membership),
                              ('after_cursor_execute', fleet._after_membership),
                              ('commit', fleet._check_recovery_commit), ('rollback', fleet._clear_membership)]:
            known += event.contains(Engine, name, handler)
    return observed == known


def _idle_pool(pool):
    # Closing even a read-only second checkout on a checked-out StaticPool
    # connection rolls back the first owner's transaction.
    if isinstance(pool, StaticPool):
        return not pool.connection.in_use
    if isinstance(pool, QueuePool):
        return pool.checkedout() == 0 and pool.checkedin() <= 1
    return isinstance(pool, (SingletonThreadPool, NullPool))


def _eligible(raw, engine):
    if (not isinstance(raw, sqlite3.Connection) or raw.in_transaction
            or raw.row_factory is not None or raw.text_factory is not str):
        return False
    if raw.execute('SELECT 1 FROM sqlite_master UNION ALL SELECT 1 FROM sqlite_temp_master LIMIT 1').fetchone():
        return False
    if any(raw.execute(f'PRAGMA {name}').fetchone()[0] for name in (
        'user_version', 'application_id', 'query_only', 'ignore_check_constraints', 'auto_vacuum',
        'legacy_alter_table', 'writable_schema',
    )):
        return False
    if raw.execute('PRAGMA encoding').fetchone()[0] != 'UTF-8' or raw.execute('PRAGMA page_size').fetchone()[0] != 4096:
        return False
    if any(name not in ('main', 'temp') for _, name, _ in raw.execute('PRAGMA database_list')):
        return False
    # The dedicated migration enables FKs on its connection. A pool that drops
    # it needs its own connect listener to enforce them on subsequent connections.
    if isinstance(engine.pool, NullPool):
        return bool(engine.url.database and engine.url.database != ':memory:'
                    and raw.execute('PRAGMA foreign_keys').fetchone()[0])
    return True


def _copy_if_eligible(raw, engine, path):
    copied_page = False

    def progress(status, remaining, total):
        nonlocal copied_page
        if status in (sqlite3.SQLITE_OK, sqlite3.SQLITE_DONE):
            copied_page = True

    try:
        if not _eligible(raw, engine):
            return False
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as source:
            # A callback after each page distinguishes a rejected first write
            # from a failure partway through the copy.
            source.backup(raw, pages=1, progress=progress)
    except sqlite3.Error:
        if copied_page:
            raise
        return False
    return True


class BootstrapTemplate:
    __name__ = 'bootstrap_database'

    def __init__(self, real):
        self.real = real
        self.path = None
        self.item = None
        self.bypasses = Counter()
        self.copies = Counter()
        self.pg_bypasses = Counter()
        self.pg_copies = Counter()
        self.lock = Lock()

    def build(self, directory):
        path = directory / 'schema.sqlite'
        engine = create_engine(f'sqlite:///{path}')
        try:
            self.result = self.real(engine)
        finally:
            engine.dispose()
        self.inputs = _inputs()
        self.pg_inputs = _inputs(postgresql.dialect())
        # Keep strong references. No user-defined __eq__ or reusable object IDs.
        self.modules = {name: (module, _schema_namespace(module), _mutable_constants(module))
                        for name, module in _schema_modules().items()}
        self.path = path

    def _unchanged(self, postgres=False):
        current = _schema_modules()
        if current.keys() != self.modules.keys():
            return False
        for name, (module, saved, constants) in self.modules.items():
            namespace = _schema_namespace(module)
            if current[name] is not module or constants != _mutable_constants(module):
                return False
            if namespace.keys() != saved.keys() or any(namespace[key] is not value for key, value in saved.items()):
                return False
        bootstrap.import_all_models()
        try:
            if postgres:
                return self.pg_inputs == _inputs(postgresql.dialect())
            return self.inputs == _inputs()
        except (OSError, KeyError, RuntimeError, SQLAlchemyError):
            # Let the product diagnose a missing or damaged migration.
            return False

    def __call__(self, engine, backend_root=None):
        mode = os.getenv('ODIN_TEST_BOOTSTRAP')
        item = self.item
        postgres = getattr(getattr(engine, 'dialect', None), 'name', None) == 'postgresql'
        eligible = (mode != 'real' and item is not None and self.path is not None
                    and backend_root is None and isinstance(engine, Engine)
                    and (postgres or engine.dialect.name == 'sqlite')
                    and not item.get_closest_marker('real_bootstrap')
                    and _ordinary_listeners(engine) and _idle_pool(engine.pool)
                    and self._unchanged(postgres))
        if eligible and postgres:
            with self.lock:
                result, copied = _bootstrap_postgres.bootstrap_if_eligible(
                    engine, self.real, self.pg_inputs[0], mode == 'verify', _idle_pool)
            if result is not None:
                (self.pg_copies if copied else self.pg_bypasses)[item.location[0]] += 1
                return result
        elif eligible:
            with self.lock, closing(engine.raw_connection()) as pooled:
                raw = pooled.driver_connection
                if _copy_if_eligible(raw, engine, self.path):
                    # Migration 002 leaves enforcement enabled, and 047 installs
                    # audit UDFs even on connections opened before its import.
                    raw.execute('PRAGMA foreign_keys=ON')
                    bootstrap.install_sqlite(raw)
                    timestamp, = raw.execute('SELECT CURRENT_TIMESTAMP').fetchone()
                    with raw:
                        raw.execute('UPDATE odin_schema_migrations SET applied_at=?', (timestamp,))
                    result = deepcopy(self.result)
                else:
                    result = None
            if result is not None:
                from core.filament_evidence_backfill import backfill
                backfill(engine)
                if mode == 'verify':
                    with closing(engine.raw_connection()) as pooled:
                        _verify(pooled.driver_connection, result, self.real, timestamp)
                self.copies[item.location[0]] += 1
                return result
        if item is not None:
            (self.pg_bypasses if postgres else self.bypasses)[item.location[0]] += 1
        return self.real(engine, backend_root)


# Install before test modules bind aliases in either public import location.
template = BootstrapTemplate(bootstrap.bootstrap_database)
schema.bootstrap_database = bootstrap.bootstrap_database = template
