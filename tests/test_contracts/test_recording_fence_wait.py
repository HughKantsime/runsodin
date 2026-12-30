"""Recording table locks under real PostgreSQL contention and the API busy response."""
import logging
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from core import app_errors
from core.error_buffer import ErrorRingBuffer
from modules.archives import timelapse_action_authority as authority
from modules.archives.timelapse_action_authority import fence_authorization
from tests.test_contracts.test_timelapse_device_renumber import (
    activated, encoder, frame_writer, native_engine, owned_postgres, owned_runtime,
    pg_engine, prepared_source, review_db,
)
from tests.test_contracts.test_timelapse_lock_hold import recording
from tests.test_contracts.test_timelapse_removal_by_content import remove

postgres = pytest.mark.parametrize(
    'native_engine', [pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True,
)
PRINTER = 'UPDATE printers SET name=name WHERE id=9'
JOB = 'UPDATE jobs SET item_name=item_name WHERE id=13'


def assert_busy(response):
    detail = 'The database is busy. Try again in a moment.'
    assert response.status_code == 503
    assert response.headers['Retry-After'] == '1'
    assert response.json() == {
        'detail': detail,
        'error': {'code': 'database_busy', 'detail': detail, 'retriable': True},
    }


def waiting(connection, task, mode):
    # Synchronize on a real queued lock, including when the caller is an HTTP worker.
    query = text("""SELECT EXISTS (SELECT FROM pg_locks
                    WHERE relation='public.printers'::regclass AND mode=:mode AND NOT granted)""")
    deadline = time.monotonic() + 5
    while not connection.scalar(query, {'mode': mode}):
        if task.done():
            pytest.fail(f'No queued {mode}, task already returned {task.result()}')
        assert time.monotonic() < deadline, f'No queued {mode}'
        time.sleep(0.002)


@postgres
@pytest.mark.parametrize('action', ['play', 'delete'])
def test_short_write_allows_recording_action(recording, activated, action):
    read, root, tid = recording
    engine = activated[1]
    video = next(root.glob('encode_*.mp4'))
    with ThreadPoolExecutor(1) as pool, engine.connect() as writer:
        assert writer.exec_driver_sql(PRINTER).rowcount == 1
        result = pool.submit(read, 'video') if action == 'play' else pool.submit(remove, activated)
        waiting(writer, result, 'ShareLock')
        Event().wait(0.1)
        writer.commit()
        response = result.result()
        if action == 'play':
            assert response.status_code == 200 and response.content == video.read_bytes()
        else:
            assert response.status_code == 204 and not video.exists()
            assert writer.scalar(text('SELECT count(*) FROM timelapses WHERE id=:id'), {'id': tid}) == 0


@postgres
def test_long_write_refuses_playback_and_releases_locks(recording, activated):
    engine = activated[1]
    errors = []

    def observe(context):
        errors.append(context.original_exception.sqlstate)

    event.listen(engine, 'handle_error', observe)
    try:
        with engine.connect() as writer, engine.connect() as probe:
            assert writer.exec_driver_sql(PRINTER).rowcount == 1
            start = time.monotonic()
            response = recording[0]('video')
            assert time.monotonic() - start < 1.5
            assert errors == ['55P03']
            assert_busy(response)
            # Another row avoids the writer's own row lock. Also check an earlier table.
            probe.exec_driver_sql("SET LOCAL lock_timeout='100ms'")
            assert probe.exec_driver_sql('UPDATE printers SET name=name WHERE id=10').rowcount == 1
            assert probe.exec_driver_sql(JOB).rowcount == 1
            probe.commit()
            Event().wait(max(0, 2 - (time.monotonic() - start)))
            writer.commit()
    finally:
        event.remove(engine, 'handle_error', observe)


@postgres
@pytest.mark.parametrize('timeout', ['0', '2s'])
def test_restore_transaction_timeout(review_db, timeout):
    with Session(review_db.get_bind()) as db:
        if timeout == '2s':
            db.execute(text("SET LOCAL lock_timeout='2s'"))
        assert db.scalar(text('SHOW lock_timeout')) == timeout
        fence_authorization(db, preparation=True, retirement_proofs=True)
        assert db.scalar(text('SHOW lock_timeout')) == timeout


def run_fence(engine):
    with Session(engine) as db:
        fence_authorization(db)


@postgres
def test_writer_keeps_timeout_in_both_directions(review_db):
    engine = review_db.get_bind()
    with ThreadPoolExecutor(1) as pool, engine.connect() as writer, Session(engine) as db:
        assert writer.exec_driver_sql('SHOW lock_timeout').scalar_one() == '0'
        assert writer.exec_driver_sql(PRINTER).rowcount == 1
        fence = pool.submit(run_fence, engine)
        waiting(writer, fence, 'ShareLock')
        assert writer.exec_driver_sql('SHOW lock_timeout').scalar_one() == '0'
        writer.commit()
        fence.result()

        fence_authorization(db)
        write = pool.submit(writer.exec_driver_sql, PRINTER)
        waiting(db, write, 'RowExclusiveLock')
        db.rollback()
        assert write.result().rowcount == 1
        assert writer.exec_driver_sql('SHOW lock_timeout').scalar_one() == '0'
        writer.commit()


@postgres
def test_fence_breaks_writer_cycle_before_deadlock_check(review_db):
    engine = review_db.get_bind()
    with ThreadPoolExecutor(1) as pool, engine.connect() as writer:
        assert writer.exec_driver_sql(PRINTER).rowcount == 1
        start = time.monotonic()
        fence = pool.submit(run_fence, engine)
        waiting(writer, fence, 'ShareLock')
        assert writer.exec_driver_sql(JOB).rowcount == 1
        writer.commit()
        with pytest.raises(OperationalError) as error:
            fence.result()
        assert error.value.orig.sqlstate == '55P03'
        assert time.monotonic() - start < 1.5


@postgres
@pytest.mark.parametrize('deadlock_ms,lock_ms,catalog_ms', [(200, 30, 0), (1000, 200, 0), (1000, 0, 50)])
def test_locks_share_one_budget_under_the_deadlock_check(review_db, monkeypatch, deadlock_ms, lock_ms, catalog_ms):
    # A stand-in clock: the first two lock calls and every catalog read take a fixed time.
    now, settings = 0, []
    monkeypatch.setattr(authority, 'time', SimpleNamespace(monotonic_ns=lambda: now * 1_000_000))

    def before(connection, cursor, statement, *_):
        nonlocal now
        if statement.startswith('LOCK TABLE public.'):
            with connection.connection.driver_connection.cursor() as check:
                check.execute("SELECT setting::int FROM pg_settings WHERE name='lock_timeout'")
                settings.append((statement, check.fetchone()[0]))
            now += lock_ms if len(settings) <= 2 else 0
        elif statement.startswith('SELECT to_regclass('):
            now += catalog_ms

    with Session(review_db.get_bind()) as db:
        db.execute(text("SELECT set_config('deadlock_timeout', :timeout, true)"), {'timeout': f'{deadlock_ms}ms'})
        event.listen(db.connection(), 'before_cursor_execute', before)
        fence_authorization(db, preparation=True, retirement_proofs=True)
    relations = sorted((*authority.RELATIONS, *authority.RETIREMENT_PROOF_RELATIONS, 'audit_logs'))
    assert [sql for sql, _ in settings] == [f'LOCK TABLE public.{r} IN SHARE MODE' for r in relations]
    if catalog_ms:
        expected, reads = [], 0
        for relation in relations:
            reads += relation not in authority.RETIREMENT_PROOF_RELATIONS
            expected.append(max(1, min(500, 800 - 50 * reads)))
        assert expected[-1] == 1
    else:
        expected = [100, 70] + [40] * 32 if deadlock_ms == 200 else [500, 300] + [100] * 32
    assert [value for _, value in settings] == expected


@pytest.mark.parametrize('native_engine', ['sqlite'], indirect=True)
def test_sqlite_statements_unchanged(review_db):
    statements = []
    with Session(review_db.get_bind()) as db:
        event.listen(db.connection(), 'before_cursor_execute',
                     lambda conn, cursor, sql, *_: statements.append(sql))
        fence_authorization(db, preparation=True, retirement_proofs=True)
    assert statements == ['PRAGMA foreign_keys', 'BEGIN IMMEDIATE']


@pytest.mark.parametrize('failure', ['55P03', '40P01', '23503', 'sqlite', 'plain'])
def test_database_error_envelope(failure, monkeypatch, caplog):
    app = FastAPI()
    app_errors.register_error_handlers(app)
    buffer = ErrorRingBuffer()
    monkeypatch.setattr(app_errors, 'error_buffer', buffer)

    @app.get('/probe')
    def probe():
        if failure == 'plain':
            raise RuntimeError('plain')
        if failure == 'sqlite':
            cause = sqlite3.OperationalError('database is locked')
        else:
            cause = Exception('driver detail')
            cause.sqlstate = failure
        raise OperationalError('private statement', {'value': 'private parameter'}, cause)

    with caplog.at_level(logging.WARNING, logger='odin.api'), TestClient(app, raise_server_exceptions=False) as client:
        response = client.get('/probe?ignored=private')
    if failure in ('55P03', '40P01'):
        assert_busy(response)
        assert not buffer.entries()
        records = [record for record in caplog.records if record.name == 'odin.api']
        assert len(records) == 1 and records[0].levelno == logging.WARNING
        assert records[0].args == ('GET', '/probe', failure)
        assert not records[0].exc_info
        assert 'private' not in caplog.text and 'driver detail' not in caplog.text
    else:
        assert response.status_code == 500 and response.json()['error']['code'] == 'internal_error'
        assert len(buffer.entries()) == 1


def test_database_error_after_the_response_started_is_recorded_as_itself(monkeypatch):
    app = FastAPI()
    app_errors.register_error_handlers(app)
    buffer = ErrorRingBuffer()
    monkeypatch.setattr(app_errors, 'error_buffer', buffer)

    @app.get('/stream')
    def stream():
        def body():
            yield b'part'
            raise OperationalError('statement', {}, sqlite3.OperationalError('database is locked'))
        return StreamingResponse(body())

    with TestClient(app, raise_server_exceptions=False) as client:
        client.get('/stream')
    assert [entry['exc_type'] for entry in buffer.entries()] == ['OperationalError']
