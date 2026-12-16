"""Two independent workers, real commits and lock contention. Only MQTT is simulated."""
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from sqlalchemy import create_engine, event, select, text

from core import db, db_compat
from core.database_config import create_database_engine
from core.models import SystemConfig
from modules.printers import ams_drying_lease as leases
from tests.test_contracts.test_ams_drying_control import (
    BODY, START, STOP, audit, client, commands, config, farm, fernet_env, lease_row, physical_key, token_client,
)
from tests.test_contracts.test_education_classes_migration import native_engine
from tests.test_contracts.test_education_review_workflow import review_session
from tests.test_contracts.test_idempotency_postgres import pg_engine

pytestmark = pytest.mark.parametrize('native_engine', [
    'sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql),
], indirect=True)
KEY = 'ams.drying.start.' + physical_key()
WARNING = 'A start may still have been on its way. Check the AMS.'


@pytest.fixture
def engines(native_engine, request, monkeypatch):
    sqlite = native_engine.dialect.name == 'sqlite'
    for module in (db, db_compat):
        monkeypatch.setattr(module, 'IS_SQLITE', sqlite)
        monkeypatch.setattr(module, 'IS_POSTGRES', not sqlite)
    # The PostgreSQL fixture is module-scoped. Keep event listeners local to each case.
    factory = create_database_engine if sqlite else create_engine
    pair = [factory(native_engine.url) for _ in range(2)]
    for engine in pair:
        request.addfinalizer(engine.dispose)
        if sqlite:
            with engine.connect() as conn:
                assert conn.exec_driver_sql('PRAGMA journal_mode').scalar() == 'wal'
    return pair


@pytest.fixture
def workers(engines):
    SystemConfig.__table__.create(engines[0])
    return engines


@pytest.fixture
def review_db(engines):
    with review_session(engines[0]) as session:
        yield session


def test_simultaneous_starts_have_one_winner_for_50_rounds(workers):
    ready = Barrier(2)

    def start(engine, key):
        ready.wait(timeout=5)
        return leases.acquire(engine, key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        for i in range(50):
            key = f'{KEY}.{i}'
            jobs = [pool.submit(start, engine, key) for engine in workers]
            results = [job.result() for job in jobs]
            assert results.count((None, 'preparing')) == 1
            winner, = [lease for lease, _ in results if lease]
            with workers[1].connect() as conn:
                assert conn.scalar(select(SystemConfig.value).where(SystemConfig.key == key)) == winner.value('preparing')


def test_stop_replaces_preparing_and_old_owner_cannot_send_or_release(workers):
    first, second = workers
    lease, _ = leases.acquire(first, KEY)
    assert leases.stop(second, KEY) is False
    assert not lease.sending()
    lease.release_if_unsent()
    assert leases.acquire(first, KEY) == (None, 'stopping')


def test_stop_blocks_a_late_start_for_ten_seconds(workers):
    first, second = workers
    before = time.time()
    assert leases.stop(second, KEY) is False
    after = time.time()
    assert leases.acquire(first, KEY) == (None, 'stopping')
    with first.connect() as conn:
        expires = conn.scalar(select(SystemConfig.value).where(SystemConfig.key == KEY))['expires']
    assert before + 10 <= expires <= after + 10
    time.sleep(10)
    assert leases.acquire(first, KEY)[0]


def test_stop_during_the_start_request_before_reservation(engines, farm, client):
    first, second = engines

    @event.listens_for(first, 'after_cursor_execute')
    def stop_after_reads(conn, cursor, statement, *_):
        if 'ams.dryer.' in statement:
            assert leases.stop(second, KEY) is False

    response = farm.post(START, json=BODY)
    assert response.status_code == 409
    assert response.json()['detail'] == 'Drying was just stopped. Wait a few seconds and try again.'
    assert commands(client) == []


def test_expired_sender_does_not_delay_stop(workers):
    first, second = workers
    with first.begin() as conn:
        conn.execute(SystemConfig.__table__.insert().values(key=KEY, value={'state': 'sending', 'expires': 0}))
    assert leases.stop(second, KEY) is False
    assert leases.acquire(first, KEY) == (None, 'stopping')


def test_stop_polls_until_sent(workers):
    first, second = workers
    lease, _ = leases.acquire(first, KEY)
    assert lease.sending()
    polled = Event()
    event.listen(second, 'commit', lambda conn: polled.set())
    with ThreadPoolExecutor(max_workers=1) as pool:
        stopping = pool.submit(leases.stop, second, KEY)
        assert polled.wait(2)
        assert not stopping.done()
        with first.connect() as conn:
            assert conn.scalar(select(SystemConfig.value).where(SystemConfig.key == KEY))['state'] == 'sending'
        lease.sent()
        assert stopping.result(timeout=2) is False
    assert leases.acquire(first, KEY) == (None, 'stopping')


@pytest.mark.parametrize('path', [START, STOP])
def test_unrelated_commit_after_request_reads_is_safe(engines, farm, path, client):
    first, second = engines
    reads = []
    committed = set()
    writes = []
    event.listen(first, 'commit', committed.add)

    @event.listens_for(first, 'after_cursor_execute')
    def interleave(conn, cursor, statement, *_):
        if 'ams.dryer.' in statement and not reads:
            reads.append(conn)
            with second.begin() as other:
                other.execute(SystemConfig.__table__.insert().values(key='unrelated', value=True))
        if statement.startswith(('INSERT INTO system_config', 'UPDATE system_config')):
            assert reads[0] in committed and reads[0].closed and conn not in writes
            writes.append(conn)

    response = farm.post(path, json=BODY if path == START else None)
    assert response.status_code == 200
    assert len(writes) == (3 if path == START else 1)
    assert commands(client)[-1]['print']['mode'] == int(path == START)


@pytest.mark.parametrize('path,hold', [
    (START, 'short'), (STOP, 'short'), (START, 'timeout'), (STOP, 'retry'), (STOP, 'timeout'),
])
def test_other_writer_holds_the_lease_lock(engines, farm, review_db, client, path, hold):
    first, second = engines
    started = Event()
    auditing = Event()
    locked = Event()
    published = Event()
    attempts = []
    with second.begin() as conn:
        conn.execute(SystemConfig.__table__.insert().values(key=KEY, value={'state': 'sent', 'expires': 0}))

    @event.listens_for(first, 'before_cursor_execute')
    def observe(conn, cursor, statement, *_):
        if statement.startswith('INSERT INTO system_config'):
            started.set()
            assert locked.wait(5)
            attempts.append(time.monotonic())
        if statement.startswith('INSERT INTO audit_logs'):
            auditing.set()

    publish = client.publish.side_effect

    def send(*args):
        result = publish(*args)
        if len(commands(client)) == 2:
            published.set()
        return result

    client.publish.side_effect = send
    with ThreadPoolExecutor(max_workers=1) as pool:
        # Take the lock after authentication has updated the token's last-used time.
        job = pool.submit(farm.post, path, json=BODY if path == START else None)
        assert started.wait(10)
        with second.begin() as lock:
            lock.execute(text('UPDATE system_config SET value=value WHERE key=:key'), {'key': KEY})
            locked.set()
            if hold == 'short':
                time.sleep(1)
                assert not published.is_set()
            else:
                if path == STOP:
                    assert published.wait(5)
                    assert 2.8 <= time.monotonic() - attempts[0] < 5
                if hold == 'timeout':
                    assert auditing.wait(4)
                    limit = 3 if path == START else 6
                    assert limit - .2 <= time.monotonic() - attempts[0] < limit + 2
        response = job.result(timeout=8)
    assert len(attempts) > 1
    details = audit(review_db)
    if path == START and hold == 'timeout':
        assert response.status_code == 503 and commands(client) == []
        assert response.json()['detail'] == 'ODIN could not reserve the AMS. No drying command was sent.'
        assert details['outcome'] == 'failed'
        return
    assert response.status_code == 200 and details['outcome'] == 'accepted'
    assert len(commands(client)) == 2 and commands(client)[-1]['print']['mode'] == int(path == START)
    assert response.json()['message'].endswith(WARNING) is (hold != 'short')
    assert details.get('pending_start', False) is (hold != 'short')
    if hold != 'timeout':
        assert lease_row(review_db)['state'] == ('sent' if path == START else 'stopping')


@pytest.mark.parametrize('phase', ['sending', 'sent'])
def test_busy_transition_respects_whether_publication_was_attempted(
        engines, farm, review_db, client, phase, caplog):
    first, second = engines
    attempts = []
    lock = second.connect()

    @event.listens_for(first, 'before_cursor_execute')
    def contend(conn, cursor, statement, *_):
        if statement.startswith('UPDATE system_config') and ('RETURNING' in statement) == (phase == 'sending'):
            if not attempts:
                lock.execute(text('UPDATE system_config SET value=value WHERE key=:key'), {'key': KEY})
            attempts.append(time.monotonic())
        elif statement.startswith(('DELETE FROM system_config', 'INSERT INTO audit_logs')):
            lock.rollback()

    with lock:
        response = farm.post(START, json=BODY)
    assert len(attempts) > 1 and 2.7 < attempts[-1] - attempts[0] < 3.5
    if phase == 'sending':
        assert response.status_code == 503
        assert response.json()['detail'] == 'ODIN could not reserve the AMS. No drying command was sent.'
        assert len(commands(client)) == 1 and audit(review_db)['outcome'] == 'failed'
    else:
        assert response.status_code == 200 and audit(review_db)['outcome'] == 'accepted'
        assert 'Could not record a published AMS drying start' in caplog.text
        assert lease_row(review_db)['state'] == 'sending'
