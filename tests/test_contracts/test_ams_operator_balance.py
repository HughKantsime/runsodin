"""AMS readings and operator balances share the locked spool on both database engines."""
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Event
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from core import filament_ledger as ledger
from core.print_attempts import sqlalchemy_runner
from core.spool_weight_changes import notify_after_spool_commit
from tests.test_contracts.test_spool_rfid_identity import (
    identity_engine, inventory, postgres_server, report, rows, seed, sync,
)


def balance(engine):
    return rows(engine, """SELECT remaining_weight_g,remaining_measured_g,remaining_measured_printer_id,
        remaining_measured_at FROM spools WHERE id=56""")[0]


def marks(engine):
    return rows(engine, """SELECT key FROM system_config WHERE key IN
        ('filament_balance_weighed:56','filament_balance_edited:56') ORDER BY key""")


def overrides(engine):
    return rows(engine, """SELECT details FROM audit_logs WHERE entity_type='spool'
        AND entity_id=56 AND action='spool.ams_override'""")


@pytest.fixture(autouse=True)
def check_low(monkeypatch):
    from modules.notifications import services
    check = Mock()
    monkeypatch.setattr(services, 'check_low_spool', check)
    return check


def test_weigh_then_usage_keeps_net_balance_and_still_records_readings(inventory, sync, check_low):
    seed(inventory, sealed=False, tag=report()['tag_uid'])
    with inventory.begin() as c:
        c.execute(text('UPDATE spools SET initial_weight_g=750,remaining_weight_g=750 WHERE id=56'))
        ledger.record_weighed_spool(sqlalchemy_runner(c), 56, 435)
    # 57% of 750 g is one step away, but floating-point scaling gives 427.49999999999994.
    with notify_after_spool_commit() if sync.path == 'monitor' else nullcontext():
        sync(report(remain=57))
    first = balance(inventory)
    assert first[:3] == (435, pytest.approx(427.5), 1) and first[3] is not None
    with inventory.begin() as c:
        c.execute(text("INSERT INTO jobs(id,item_name,status,printer_id) VALUES(700,'Test','completed',1)"))
        assert ledger.record_job_filament(sqlalchemy_runner(c), 700, source='operator_complete',
                                          grams_by_spool={56: 365.5}).deducted
    with notify_after_spool_commit() if sync.path == 'monitor' else nullcontext():
        sync(report(remain=9))
        sync(report(remain=9))
    last = balance(inventory)
    assert last[:3] == (69.5, 67.5, 1) and last[3] > first[3]
    assert rows(inventory, 'SELECT grams FROM spool_weight_readings ORDER BY id') == [(pytest.approx(427.5),), (67.5,)]
    assert marks(inventory) == [('filament_balance_weighed:56',)]
    assert not overrides(inventory)
    check_low.assert_not_called()
    with notify_after_spool_commit() if sync.path == 'monitor' else nullcontext():
        sync(report(remain=2))
    assert balance(inventory)[:3] == (15, 15, 1)
    assert not marks(inventory)
    assert len(overrides(inventory)) == 1
    check_low.assert_called_once_with(56, 69.5, 15)


def test_edit_and_weigh_override_clears_both_marks_and_returns_to_machine(inventory, sync):
    seed(inventory, sealed=False, tag=report()['tag_uid'])
    with inventory.begin() as c:
        c.execute(text('UPDATE spools SET initial_weight_g=500,remaining_weight_g=500 WHERE id=56'))
        ledger.record_balance_edit(sqlalchemy_runner(c), 56, 245)
    sync(report(remain=50))
    assert balance(inventory)[:3] == (245, 250, 1)
    assert marks(inventory) == [('filament_balance_edited:56',)]
    with inventory.begin() as c:
        ledger.record_weighed_spool(sqlalchemy_runner(c), 56, 244.9)
    assert len(marks(inventory)) == 2
    usage = rows(inventory, 'SELECT id FROM spool_usage ORDER BY id')
    sync(report(remain=50))  # Same reading, now just outside the 5 g band.
    assert balance(inventory)[:3] == (250, 250, 1)
    assert not marks(inventory)
    (details,), = overrides(inventory)
    if isinstance(details, str):
        details = json.loads(details)
    assert (details['before_g'], details['after_g'], details['printer_id']) == (244.9, 250, 1)
    assert 'AMS' in details['reason'] and 'replaced' in details['reason']
    sync(report(remain=51))
    assert balance(inventory)[:3] == (255, 255, 1)
    assert len(overrides(inventory)) == 1
    assert rows(inventory, 'SELECT id FROM spool_usage ORDER BY id') == usage
    assert rows(inventory, 'SELECT grams FROM spool_weight_readings ORDER BY id') == [(250,), (255,)]


def test_unmarked_and_unknown_balances_follow_the_printer(inventory, sync):
    seed(inventory, sealed=False, tag=report()['tag_uid'])
    sync(report(remain=99))
    assert balance(inventory)[:3] == (990, 990, 1)
    with inventory.begin() as c:
        c.execute(text("INSERT INTO system_config(key,value) VALUES('filament_balance_weighed:56',:at)"),
                  {'at': json.dumps('2000-01-01T00:00:00')})
    sync(report(remain=98))
    assert balance(inventory)[:3] == (980, 980, 1)  # Marker predates this spool.
    with inventory.begin() as c:
        ledger.record_balance_edit(sqlalchemy_runner(c), 56, 987)
        c.execute(text('UPDATE spools SET remaining_weight_g=NULL WHERE id=56'))
    sync(report(remain=12))
    assert balance(inventory)[:3] == (120, 120, 1)
    assert not marks(inventory)
    assert not overrides(inventory)


def test_override_rolls_back_with_reading_and_marker(inventory):
    seed(inventory, sealed=False)
    with inventory.begin() as c:
        ledger.record_weighed_spool(sqlalchemy_runner(c), 56, 500)
    with inventory.connect() as c:
        ledger.record_ams_measurement(sqlalchemy_runner(c), 56, 900, 1, step_g=10)
        c.rollback()
    assert balance(inventory) == (500, None, None, None)
    assert marks(inventory) == [('filament_balance_weighed:56',)]
    assert not overrides(inventory)
    assert not rows(inventory, 'SELECT id FROM spool_weight_readings')


def test_gram_unit_and_unknown_precision(inventory):
    from core.tray_grams import tray_grams
    seed(inventory, sealed=False)
    with inventory.begin() as c:
        run = sqlalchemy_runner(c)
        ledger.record_weighed_spool(run, 56, 500)
        # F26a is display-only. Exercise the ledger with the validated integer unit directly.
        for count in (501, 502):
            grams, _ = tray_grams(report(remain_g=count, tray_weight='1000'))
            ledger.record_ams_measurement(run, 56, grams, 1, step_g=1)
            assert c.exec_driver_sql('SELECT remaining_weight_g FROM spools').scalar_one() == (500 if count == 501 else 502)
        ledger.record_weighed_spool(run, 56, 500)
        ledger.record_ams_measurement(run, 56, 600, 1)
        assert c.exec_driver_sql('SELECT remaining_weight_g FROM spools').scalar_one() == 500
        ledger.record_ams_measurement(run, 56, 601, 1)
    assert balance(inventory)[:3] == (601, 601, 1)
    assert not marks(inventory)
    assert len(overrides(inventory)) == 2


def test_concurrent_weigh_waits_for_locked_ams_and_survives_next_report(inventory, sync, monkeypatch):
    from modules.inventory import rfid_identity
    from modules.printers.monitors import ams_inventory
    seed(inventory, sealed=False, tag=report()['tag_uid'])
    locked, weighing = Event(), Event()

    def read_locked(*args, **kwargs):
        locked.set()
        assert weighing.wait(5)
        return ledger.record_ams_measurement(*args, **kwargs)

    with ThreadPoolExecutor(max_workers=1) as pool, monkeypatch.context() as patch:
        patch.setattr(ams_inventory if sync.path == 'monitor' else rfid_identity,
                      'record_ams_measurement', read_locked)
        reading = pool.submit(sync, report(remain=50))
        assert locked.wait(5)
        with inventory.begin() as c:
            weighing.set()
            result = ledger.record_weighed_spool(sqlalchemy_runner(c), 56, 503)
        reading.result(timeout=5)
    assert result['old_weight_g'] == 500
    sync(report(remain=50))
    assert balance(inventory)[:3] == (503, 500, 1)
    assert marks(inventory) == [('filament_balance_weighed:56',)]
