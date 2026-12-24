"""Actual charge and maintenance triggers, with transactions owned by the caller."""
import pytest
from sqlalchemy import text

from core import filament_ledger as ledger
from core.print_attempts import sqlalchemy_runner
from core.schema import bootstrap_database
from tests.test_contracts.test_education_review_workflow import review_db
from tests.test_contracts.test_post027_migration_111 import both, native_engine, pg_engine


def deduct(db, initial=100, grams=40):
    db.execute(text("INSERT INTO printers(id,name) VALUES(1,'One')"))
    db.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) VALUES(1,1,'completed',CURRENT_TIMESTAMP),(2,1,'completed',CURRENT_TIMESTAMP)"))
    db.execute(text("INSERT INTO filament_library(id,brand,name) VALUES(1,'Test','Roll')"))
    db.execute(text("INSERT INTO spools(id,filament_id,remaining_weight_g,initial_weight_g) VALUES(1,1,:initial,:initial),(2,1,90,100)"), dict(initial=initial))
    run = sqlalchemy_runner(db)
    assert ledger.record_print_usage(run, 1, source='archive', grams_by_spool={1: grams}).deducted
    db.execute(text("""INSERT INTO maintenance_logs(printer_id,task_name,performed_at,filament_g_at_service)
        VALUES(1,'Before','2020-01-01',0),(1,'After','2100-01-01',40)"""))
    return run


def correct(run, grams=10):
    return ledger.record_correction(run, 1, grams, archive_id=1, user_id=None, note='Stopped early')


def undo(run):
    key = run('SELECT id FROM filament_corrections WHERE undone_at IS NULL', {}).scalar_one()
    return ledger.undo_correction(run, key, user_id=None)


def totals(run):
    return tuple(run('''SELECT remaining_weight_g,weight_used_g,total_filament_g,
            (SELECT filament_g_at_service FROM maintenance_logs WHERE task_name='Before'),
            (SELECT filament_g_at_service FROM maintenance_logs WHERE task_name='After')
            FROM spools s JOIN spool_usage u ON s.id=u.spool_id JOIN printers p ON p.id=u.charged_printer_id
            WHERE u.id=1''', {}).one())


@both
def test_round_trip(native_engine):
    bootstrap_database(native_engine)
    with native_engine.begin() as db:
        run = deduct(db)
        original = run('SELECT * FROM spool_usage', {}).one()
        evidence = run('SELECT * FROM print_filament_evidence ORDER BY id', {}).all()
        assert totals(run) == (60, 40, 40, 0, 40)
        assert correct(run, 0)['returned_g'] == 40
        assert totals(run) == (100, 0, 0, 0, 0)
        assert ledger.existing_rows_for_print(run, None, 1)[0]['grams'] == 0
        with pytest.raises(ledger.CorrectionConflict, match='already stands'):
            correct(run)
        assert undo(run)['balance_changed']
        assert totals(run) == (60, 40, 40, 0, 40)
        assert run('SELECT * FROM spool_usage', {}).one() == original
        assert run('SELECT * FROM print_filament_evidence ORDER BY id', {}).all() == evidence
        assert correct(run)['balance_changed']


@pytest.fixture
def run(review_db):
    return deduct(review_db)


@pytest.mark.parametrize('how', ['weigh', 'edit', 'ams', 'rfid', 'unknown'])
def test_replaced_before_correction(run, how):
    if how == 'weigh':
        ledger.record_weighed_spool(run, 1, 75)
    elif how == 'edit':
        ledger.record_balance_edit(run, 1, 75)
    elif how == 'ams':
        ledger.record_ams_measurement(run, 1, 75, 1)
    elif how == 'rfid':
        run("UPDATE spools SET remaining_measured_at='2020-01-01' WHERE id=2", {})
        ledger.transfer_rfid_balance(run, 2, 1)
    else:
        run('UPDATE spools SET remaining_weight_g=NULL WHERE id=1', {})
    before = totals(run)[0]
    assert not correct(run)['balance_changed']
    assert totals(run)[0] == before
    assert not undo(run)['balance_changed']
    assert totals(run)[0] == before


def test_ignored_ams_reading_and_later_weigh(run):
    ledger.record_weighed_spool(run, 1, 100)
    assert ledger.record_print_usage(run, 2, source='archive', grams_by_spool={1: 40}).deducted
    assert not ledger.record_ams_measurement(run, 1, 61, 1, step_g=2)
    assert ledger.record_correction(run, 2, 10, archive_id=2, user_id=None, note='Short')['balance_changed']
    ledger.record_balance_edit(run, 1, 24)
    assert not undo(run)['balance_changed']
    assert totals(run)[0] == 24


@pytest.mark.parametrize('later', [15, 75])
def test_later_print(run, later):
    correct(run)
    assert ledger.record_print_usage(run, 2, source='archive', grams_by_spool={1: later}).deducted
    if later == 75:
        with pytest.raises(ledger.CorrectionConflict, match='not enough'):
            undo(run)
        assert totals(run) == (15, 10, 85, 0, 85)
    else:
        undo(run)
        assert totals(run) == (45, 40, 55, 0, 55)


def test_bounds_and_non_print_rows(run):
    for value in (-1, float('inf'), float('nan'), 40, 41, True):
        with pytest.raises(ValueError):
            correct(run, value)
    ledger.record_manual_usage(run, 1, 5)
    with pytest.raises(ledger.CorrectionConflict, match='for this print'):
        ledger.record_correction(run, 2, 0, archive_id=1, user_id=None, note='Manual')
    assert totals(run)[0:2] == (55, 40)


def test_decimal_balance_round_trip(review_db):
    run = deduct(review_db, initial=0.3, grams=0.2)
    assert totals(run)[0] == 0.1
    assert correct(run, 0)['returned_g'] == 0.2
    assert totals(run)[0] == 0.3
    undo(run)
    assert totals(run)[0] == 0.1


def test_undo_uses_exact_remaining_balance(review_db):
    run = deduct(review_db, initial=110)
    assert correct(run, 39.9)['returned_g'] == 0.1
    assert ledger.record_print_usage(run, 2, source='archive', grams_by_spool={1: 70}).deducted
    assert totals(run)[0] == 0.1
    assert undo(run)['returned_g'] == -0.1
    assert totals(run)[0] == 0


@pytest.mark.parametrize('tag,applied,updated,marker,changed', [
    ('tag', '2030-01-01', '2025-01-02', False, False),
    (None, '2030-01-01', '2025-01-02', False, True),
    ('tag', '2025-01-01', '2025-01-02', False, True),
    ('tag', '2030-01-01', '2025-01-01', False, True),
    ('tag', '2030-01-01', '2025-01-02', True, True),
])
def test_legacy_rfid_transfer(run, tag, applied, updated, marker, changed):
    run("UPDATE spool_usage SET used_at='2025-01-01' WHERE id=1", {})
    run("UPDATE spools SET rfid_tag=:tag,updated_at=:updated,created_at='2020-01-01' WHERE id=1",
        dict(tag=tag, updated=updated))
    run("UPDATE odin_schema_migrations SET applied_at=:at WHERE migration_id=:migration",
        dict(at=applied, migration='python:112-filament-corrections'))
    if marker:
        run("INSERT INTO system_config(key,value) VALUES('filament_balance_rfid:1',:at)", dict(at='"2024-01-01"'))
    result = correct(run)
    assert result['balance_changed'] is changed
    if not changed:
        assert result['reason'] == 'A newer balance was kept.'
    assert totals(run)[0] == (90 if changed else 60)
