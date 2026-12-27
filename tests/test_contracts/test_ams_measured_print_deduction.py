"""A print consumes its full grams, including any already reflected in the AMS balance."""
from datetime import datetime, timedelta, timezone

import pytest

from core import filament_ledger as ledger
from core.print_attempts import sqlalchemy_runner
from tests.test_contracts.test_spool_rfid_identity import identity_engine, inventory, postgres_server, seed


START = datetime(2026, 12, 25, 3, 53, 29)


@pytest.fixture
def run(inventory):
    seed(inventory, sealed=False)
    with inventory.begin() as db:
        execute = sqlalchemy_runner(db)
        execute("UPDATE spools SET created_at='2026-01-01' WHERE id=56", {})
        execute("""INSERT INTO print_jobs(id,printer_id,status,started_at)
            VALUES(1,1,'completed',:start)""", dict(start=str(START)))
        yield execute


@pytest.fixture
def read(run, monkeypatch):
    def measure(grams, micros, *, printer=1, offset=False):
        at = START + timedelta(microseconds=micros)
        if offset:
            at = at.replace(tzinfo=timezone.utc)
        monkeypatch.setattr(ledger, '_now', lambda: at)
        return ledger.record_ams_measurement(run, 56, grams, printer, step_g=10)
    return measure


def check_usage(run, grams, balance, shortfall=0, *, settle=False):
    if settle:
        result = ledger.record_settlement(run, None, 1, grams_by_spool={56: grams}, counted_usage_ids=[])
    else:
        result = ledger.record_print_usage(run, 1, source='archive', grams_by_spool={56: grams},
                                           allow_unknown_balance=balance is None)
    assert result.deducted
    entry, = result.deductions
    assert (entry['remaining_g'], entry['shortfall_g']) == (balance, shortfall)
    assert run('SELECT remaining_weight_g FROM spools WHERE id=56', {}).scalar_one() == balance
    assert entry['grams'] == grams
    assert run('SELECT weight_used_g FROM spool_usage WHERE print_job_id=1', {}).scalar_one() == grams
    assert run("SELECT grams FROM print_filament_evidence WHERE kind='usage'", {}).scalar_one() == grams


@pytest.mark.parametrize('offset', [False, True], ids=['naive', 'utc-offset'])
def test_ams_already_counted_the_print(run, read, offset):
    read(100, -1, offset=offset)
    read(70, 1, offset=offset)
    read(40, 2, offset=offset)
    check_usage(run, 60, 40)


@pytest.mark.parametrize('readings,grams,balance,shortfall', [
    ([(350, -1), (0, 1)], 516, 0, 166),
    ([(500, -1), (470, 1)], 60, 440, 0),
    ([(550, -1), (500, -2)], 60, 440, 0),
    ([(300, -1), (320, 1)], 50, 270, 0),
    ([(200, 1), (150, 2)], 80, 120, 0),
    ([(500, -1), (450, 1)], 30, 450, 0),
    ([(600, -2), (500, 0), (550, -1), (470, 1)], 60, 440, 0),
], ids=['runout', 'partial', 'before-only', 'increase', 'first-during', 'never-raise', 'latest-by-time'])
def test_print_balance(run, read, readings, grams, balance, shortfall):
    for weight, micros in readings:
        read(weight, micros)
    check_usage(run, grams, balance, shortfall)


def test_operator_balance_kept_inside_band(run, read):
    read(500, -1)
    ledger.record_weighed_spool(run, 56, 470)
    assert not read(475, 1)
    check_usage(run, 60, 410)


def test_last_reading_from_another_printer(run, read):
    read(500, -2, printer=2)  # without the printer check this row would become the start balance
    read(500, -1)
    read(470, 1, printer=2)
    check_usage(run, 60, 410)


def test_only_this_printers_history_counts(run, read):
    read(500, -2)
    read(900, -1, printer=2)
    read(470, 1)
    check_usage(run, 60, 440)


def test_manual_use_after_measurement(run, read):
    read(500, -1)
    read(470, 1)
    ledger.record_manual_usage(run, 56, 10)
    check_usage(run, 60, 400)


def test_unknown_balance_stays_unknown(run, read):
    read(500, -1)
    read(470, 1)
    run('UPDATE spools SET remaining_weight_g=NULL WHERE id=56', {})
    check_usage(run, 60, None)


def test_missing_history_uses_current_balance(run, read):
    read(500, -1)
    read(470, 1)
    run('DELETE FROM spool_weight_readings WHERE spool_id=56', {})
    check_usage(run, 60, 410)


def test_unreadable_measurement_time_uses_current_balance(run, read, inventory):
    read(500, -1)
    read(470, 1)
    # PostgreSQL timestamps reject malformed text but can still be missing.
    invalid = 'unknown' if inventory.dialect.name == 'sqlite' else None
    run('UPDATE spools SET remaining_measured_at=:at WHERE id=56', dict(at=invalid))
    check_usage(run, 60, 410)


def test_unreadable_reading_time_gives_no_start_balance():
    # No database: PostgreSQL timestamps cannot hold malformed text, and the release gate refuses a skip.
    from core.spool_weight_history import ams_balance_at_start

    def rows(*values):
        return lambda sql, binds: type('Result', (), {'fetchall': staticmethod(lambda: list(values))})()

    start = START.replace(tzinfo=timezone.utc)  # the ledger passes the print start as UTC
    before, after = str(START - timedelta(seconds=1)), str(START + timedelta(seconds=1))
    assert ams_balance_at_start(rows((before, 500), (after, 470)), 56, 1, start) == 500
    assert ams_balance_at_start(rows(('unknown', 500), (after, 470)), 56, 1, start) is None
    assert ams_balance_at_start(rows((before, 500), (None, 470)), 56, 1, start) is None


def test_settlement_still_deducts_in_full(run, read):
    read(100, -1)
    read(70, 1)
    read(40, 2)
    check_usage(run, 60, 0, 20, settle=True)
