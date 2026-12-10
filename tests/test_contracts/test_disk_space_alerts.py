"""Exercise disk readings, persistent cooldown and real administrator routing."""
from datetime import timedelta
from threading import Event, current_thread
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import sessionmaker

from modules.system import disk_space_alerts as disk
from tests.test_contracts.test_cert_E_notif_postgres import pg_engine
from tests.test_contracts.test_db_alerts_quiet_hours import Clock, NIGHT, _rows, phones


def measurement(monkeypatch, free, total):
    usage = SimpleNamespace(free=free * disk.GB, total=total * disk.GB)
    monkeypatch.setattr(disk.shutil, 'disk_usage', lambda path: usage)
    return usage


@pytest.mark.parametrize('database', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)])
def test_thresholds_reminders_recovery_and_idle_writes(request, database, monkeypatch):
    if database == 'postgresql':
        engine = request.getfixturevalue('pg_engine')
        monkeypatch.setattr('core.db_compat.IS_SQLITE', False)
        monkeypatch.setattr('core.db_compat.IS_POSTGRES', True)
        admins = [3]
    else:
        phone = request.getfixturevalue('phones')
        engine = phone.engine
        admins = [1, 2]
    factory = sessionmaker(bind=engine)
    with engine.begin() as c:
        c.execute(text("INSERT INTO users(id,username,password_hash,role,is_active,group_id) VALUES"
                       "(41,'disabled','x','admin',FALSE,NULL),(42,'local','x','admin',TRUE,1)"))
    Clock.current = NIGHT
    usage = measurement(monkeypatch, 2, 20)
    statements = []
    def observe(conn, cursor, statement, parameters, context, many):
        statements.append(statement.lstrip().split()[0].upper())
    event.listen(engine, 'before_cursor_execute', observe)
    try:
        disk.check_disk_space(factory, now=NIGHT)
        assert not statements  # Exactly 10% and 2 GB is in the neutral band.
        usage.total = 30 * disk.GB  # Low percentage alone.
        disk.check_disk_space(factory, now=NIGHT)
        assert sorted(_rows(engine, 'Low disk space')) == admins
        with engine.connect() as c:
            message = c.execute(text("SELECT message FROM alerts WHERE title='Low disk space'")).scalars().first()
            assert '2.00 GB free out of 30.00 GB (6.7% free)' in message and 'Timelapses' in message
        statements.clear()
        disk.check_disk_space(factory, now=NIGHT + timedelta(hours=24, seconds=-1))
        assert set(statements) == {'SELECT'}
        disk.check_disk_space(factory, now=NIGHT + timedelta(days=1))
        usage.free = usage.total
        disk.check_disk_space(factory, now=NIGHT + timedelta(days=1, minutes=5))
        usage.free, usage.total = disk.GB, 5 * disk.GB  # Low absolute space alone.
        disk.check_disk_space(factory, now=NIGHT + timedelta(days=1, minutes=10))
        assert sorted(_rows(engine, 'Low disk space')) == sorted(admins * 3)
        if database == 'sqlite':
            assert [title for _, title in phone.sent] == ['Low disk space'] * 3
    finally:
        event.remove(engine, 'before_cursor_execute', observe)


@pytest.mark.parametrize("recovery_gb,recovery_percent", [(3.5, 13), (3, 12)])
def test_only_full_recovery_rearms_alert(phones, monkeypatch, recovery_gb, recovery_percent):
    usage = measurement(monkeypatch, 1.99, 15)
    def check(free, total, expected_alerts):
        usage.free, usage.total = free * disk.GB, total * disk.GB
        disk.check_disk_space(phones.factory, now=NIGHT)
        assert sorted(_rows(phones.engine, 'Low disk space')) == sorted([1, 2] * expected_alerts)

    check(1.99, 15, 1)
    check(2.01, 15, 1)  # Above 12%, still below 3 GB.
    check(1.99, 15, 1)
    check(3.5, 32, 1)  # Above 3 GB, still below 12%.
    check(1.99, 15, 1)
    check(recovery_gb, recovery_gb * 100 / recovery_percent, 1)
    check(1.99, 15, 2)


def test_runner_keeps_polling_during_a_blocked_disk_read(phones, monkeypatch, caplog):
    from modules.reporting import report_runner as runner
    from modules.system import services

    entered, release = Event(), Event()
    workers, sessions, passes = [], [], []
    def measure(path):
        workers.append(current_thread())
        entered.set()
        if not release.wait(timeout=5):
            raise OSError("Test disk read timed out")
        return SimpleNamespace(free=disk.GB, total=20 * disk.GB)

    def session_factory():
        sessions.append(current_thread())
        return phones.factory()

    class StopRunner(Exception):
        pass

    ticks = iter([60, 300, 600, 86400, 86700])
    now = 0
    def sleep(seconds):
        nonlocal now
        assert entered.wait(timeout=5) and not release.is_set()
        passes.append(now)
        expected = int(now >= 300) + int(now >= 86700)
        assert caplog.messages.count("disk check has not returned") == expected
        now = next(ticks, None)
        if now is None:
            raise StopRunner

    monkeypatch.setattr(disk.shutil, 'disk_usage', measure)
    monkeypatch.setattr(runner, 'time', SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    monkeypatch.setattr(runner, 'SessionLocal', session_factory)
    monkeypatch.setattr(runner, 'process_due_reports', lambda session: None)
    monkeypatch.setattr(runner, 'process_quiet_hours_digest', lambda session: None)
    monkeypatch.setattr(runner, '_check_database_guardian', lambda: None)
    monkeypatch.setattr(services, 'check_for_scheduled_update', lambda session, started: None)
    try:
        with pytest.raises(StopRunner):
            runner.main_loop()
        assert passes == [0, 60, 300, 600, 86400, 86700]
        assert len(workers) == 1 and workers[0].daemon
        assert workers[0] not in sessions
        assert _rows(phones.engine, 'Low disk space') == []
    finally:
        release.set()
        for worker in workers:
            if worker is not current_thread():
                worker.join(timeout=5)
    assert not workers[0].is_alive()
    assert sessions.count(workers[0]) == 1
    assert sorted(_rows(phones.engine, 'Low disk space')) == [1, 2]


def test_disk_read_failure_is_logged_daily_and_next_check_runs(monkeypatch, tmp_path, phones, caplog):
    monkeypatch.setenv('ODIN_DATA_DIR', str(tmp_path))
    def unreadable(path):
        assert path == tmp_path
        raise OSError
    monkeypatch.setattr(disk.shutil, 'disk_usage', unreadable)
    monkeypatch.setattr(disk, '_last_read_warning', None)
    for elapsed in [timedelta(), timedelta(hours=23), timedelta(days=1)]:
        disk.check_disk_space(phones.factory, now=NIGHT + elapsed)
    assert caplog.messages.count('Could not read the free space on the data disk') == 2
    assert _rows(phones.engine, 'Low disk space') == []
    measurement(monkeypatch, 1, 5)
    disk.check_disk_space(phones.factory, now=NIGHT + timedelta(days=1, minutes=5))
    assert sorted(_rows(phones.engine, 'Low disk space')) == [1, 2]


def test_diagnostics_reports_the_configured_data_volume(monkeypatch, tmp_path):
    from modules.system import diagnostics
    monkeypatch.setenv('ODIN_DATA_DIR', str(tmp_path))
    def volume(path):
        assert path == tmp_path
        return SimpleNamespace(f_frsize=4096, f_blocks=100, f_bavail=11)
    monkeypatch.setattr(diagnostics.os, 'statvfs', volume)
    assert diagnostics._system_info()['disk'] == {
        'total_bytes': 409600, 'free_bytes': 45056, 'used_bytes': 364544,
    }


def test_two_low_checks_claim_one_alert(phones, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    measurement(monkeypatch, 1, 5)
    together = Barrier(2)
    select_admins = disk.active_platform_admins
    def both_saw_due(db):
        result = select_admins(db)
        together.wait(timeout=10)
        return result
    monkeypatch.setattr(disk, 'active_platform_admins', both_saw_due)
    for elapsed in [timedelta(), timedelta(days=1)]:
        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(disk.check_disk_space, phones.factory, now=NIGHT + elapsed) for _ in range(2)]
            for attempt in attempts:
                attempt.result(timeout=15)
    assert sorted(_rows(phones.engine, 'Low disk space')) == [1, 1, 2, 2]
