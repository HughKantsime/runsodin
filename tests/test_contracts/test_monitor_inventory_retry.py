"""Drive the unlocked monitor loops one inventory read at a time."""
import logging
import sqlite3
import threading
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, OperationalError

from core import license_lock, monitor_bootstrap, monitor_printers
from modules.printers.monitors import anycubic_lan_monitor, elegoo_cc2_monitor
from tests.test_contracts.test_bambu_slot_count_and_bed import (
    both_databases, pg_review_db, pg_server, review_db, sqlite_review_db,
)


@both_databases
@pytest.mark.parametrize('kind', ['anycubic_lan', 'elegoo_cc2'])
@pytest.mark.parametrize('outcome', ['single', 'streak', 'shutdown', 'bug', 'dead'])
def test_busy_printer_list(review_db, monkeypatch, caplog, kind, outcome):
    cc2 = kind == 'elegoo_cc2'
    module = elegoo_cc2_monitor if cc2 else anycubic_lan_monitor
    run = module.supervise if cc2 else module._legacy_loop
    monkeypatch.setattr(license_lock, 'enabled', lambda: False)
    monkeypatch.setattr(monitor_bootstrap, 'bootstrap_monitor_authority', lambda: None)
    caplog.set_level(logging.INFO, logger=module.__name__)
    shutdown = threading.Event()
    engine = review_db.get_bind()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO printers(id,name,api_type,api_host,is_active) VALUES "
                          "(41,'Keep',:kind,'host1',TRUE),(42,'Remove',:kind,'host2',TRUE),"
                          "(43,'Add',:kind,'host3',FALSE)"), {'kind': kind})

    threads = []

    def factory(pid, *args):
        thread = Mock(pid=pid)
        thread.is_alive.return_value = True
        threads.append(thread)
        return thread

    monkeypatch.setattr(module, 'Monitor' if cc2 else 'AnycubicLANMonitorThread', factory)
    recovery = 3 if outcome == 'single' else 5
    reads = 0

    def connect():
        nonlocal reads
        reads += 1
        if reads == 2:
            with engine.begin() as conn:
                conn.execute(text("UPDATE printers SET is_active = (id = 43) WHERE id IN (42,43)"))
        if reads == 3 and outcome == 'bug':
            raise ValueError('broken reader')
        if reads == 3 and outcome == 'shutdown':
            shutdown.set()
        if reads == 4 and outcome == 'streak':
            raise sqlite3.OperationalError('database is locked')
        if 2 <= reads < recovery:
            error = DBAPIError if reads == 3 else OperationalError
            raise error(None, None, sqlite3.OperationalError('database is locked'))
        return engine.connect()

    monkeypatch.setattr(module, 'engine', Mock(connect=connect))

    def levels():
        return [r.levelname for r in caplog.records if r.name == module.__name__]

    def wait(seconds):
        assert seconds == 10
        if outcome == 'dead' and reads == 3:
            assert not cc2, 'CC2 should have returned to the supervisor'
            assert len(threads) == 3
            keep, dead = threads[:2]
            keep.stop.assert_not_called()
            dead.stop.assert_called_once_with()
            assert threads[-1].pid == dead.pid
            threads[-1].start.assert_called_once_with()
            shutdown.set()
        elif reads < recovery:
            assert sorted(t.pid for t in threads) == [41, 42]
            for thread in threads:
                thread.start.assert_called_once_with()
                thread.stop.assert_not_called()
            assert levels() == ([] if reads == 1 else ['WARNING'])
            if outcome == 'dead' and reads == 2:
                threads[1].is_alive.return_value = False
        else:
            assert reads == recovery + (1 if cc2 else 0)
            assert sorted(t.pid for t in threads if not t.stop.called) == [41, 43]
            shutdown.set()
        return shutdown.is_set()

    monkeypatch.setattr(shutdown, 'wait', wait)
    if outcome == 'bug':
        with pytest.raises(ValueError, match='broken reader'):
            run(shutdown)
    else:
        run(shutdown)
    if outcome in ('single', 'streak'):
        assert reads == recovery
        assert levels() == ['WARNING', 'INFO']
        if cc2:
            # A genuine change hands CC2 back to the supervisor for a fresh start.
            assert not shutdown.is_set()
            assert all(t.stop.called for t in threads)
            run(shutdown)
        else:
            assert len(threads) == 3
    else:
        assert reads == 3
        assert levels() == ['WARNING']
    for thread in threads:
        thread.stop.assert_called_once_with()


@pytest.mark.parametrize('error', [DBAPIError, sqlite3.OperationalError])
def test_inventory_warning_names_only_exception_class(caplog, error):
    failure = sqlite3.OperationalError('database is locked')
    if error is DBAPIError:
        failure = DBAPIError(None, None, failure)
    read = Mock(side_effect=[[], failure, failure])
    shutdown = Mock()
    shutdown.wait.side_effect = [False, False, True]
    list(monitor_printers.printer_inventories(read, shutdown, logging.getLogger(__name__)))
    assert [r.message for r in caplog.records if r.name == __name__] == [
        f'Could not read the printer list from the database ({error.__name__}). Keeping current connections.'
    ]
