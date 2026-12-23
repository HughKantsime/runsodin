"""Isolated entry point for the FORCE-only cleanups in the 025–027 restore paths."""
from pathlib import Path
import re
import runpy
import sys

from sqlalchemy import event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError


_CREATE = re.compile(r'CREATE DATABASE "(odin_validate_[0-9a-f]{20})"')
_DROP = re.compile(r'DROP DATABASE IF EXISTS "(odin_validate_[0-9a-f]{20})" WITH \(FORCE\)')


class HistoricalCleanupFailed(Exception):
    """Only the driver exception class may cross the child boundary."""


def install_cleanup(engine, control, drop_database):
    stage = control['database']
    target = make_url(control['target_url']).database
    created = {}
    dropping = False

    @event.listens_for(engine, 'after_cursor_execute')
    def remember(connection, cursor, statement, parameters, context, executemany):
        match = _CREATE.fullmatch(statement)
        if match:
            created[match[1]] = connection.engine

    @event.listens_for(engine, 'do_execute')
    def execute(cursor, statement, parameters, context):
        nonlocal dropping
        if dropping:  # Let the helper's own FORCE and plain DROP reach PostgreSQL.
            return
        if not statement.startswith(('CREATE DATABASE', 'DROP DATABASE')):
            return
        connection = context.root_connection
        match = _CREATE.fullmatch(statement) or _DROP.fullmatch(statement)
        if not match or match[1] in (stage, target) or connection.engine.url.database != stage:
            raise ValueError('Unsafe historical validation database')
        if statement.startswith('CREATE DATABASE'):
            return
        name = match[1]
        if created.pop(name, None) is not connection.engine:
            raise ValueError('Unowned historical validation database')
        # Both old call sites run in finally. If cleanup also fails, let the
        # original exception reach the frozen classifier. The parent still
        # holds the journal and retries cleanup after disposing of the stage.
        pending = sys.exception()
        dropping = True
        try:
            drop_database(connection, name)
        except DBAPIError as error:
            if pending is None:
                if getattr(error.orig, 'sqlstate', None) not in ('42501', '55006'):
                    raise
                raise HistoricalCleanupFailed(type(error).__name__) from None
        finally:
            dropping = False
        return True  # SQLAlchemy must not issue the frozen statement a second time.


def main():
    # Admit only the standalone helper by path. The frozen loader still owns
    # every core/modules import and checks the bundle before reading control.
    sys.dont_write_bytecode = True
    system = Path(__file__).resolve().parents[1]
    drop_database = runpy.run_path(str(system / 'restore_artifacts.py'))['drop_database']
    sys.path.insert(0, str(system.parents[1] / 'core/schema/preserved029'))
    import runner as frozen

    read_control = frozen.read_control

    def with_cleanup(path):
        control = read_control(path)
        install_cleanup(Engine, control, drop_database)
        return control

    frozen.read_control = with_cleanup
    try:
        frozen.main()
    except BaseException as error:
        # Keep the frozen refusal protocol and exit-code classification.
        name = type(error).__name__
        detail = ''
        if name in ('BackupValidationError', 'MigrationError', 'Preserved029Error', 'HistoricalCleanupFailed'):
            detail = ':' + re.sub(r'[^ -~]', '?', str(error))[:300]
        print('preserved029-refused:' + name + detail, file=sys.stderr, flush=True)
        raise SystemExit(frozen.exit_code_for(error)) from None


if __name__ == '__main__':
    main()
