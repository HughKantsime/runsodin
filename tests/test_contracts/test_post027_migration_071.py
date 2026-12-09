"""Spool history across bootstrap, monitor events, and hardware retirement."""
import json
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateColumn

from core import job_timeline
from core.db_utils import _ConnectionAdapter
from core.filament_ledger import record_ams_measurement
from core.print_attempts import sqlalchemy_runner
from core.schema import bootstrap_database
from core.schema.migrator import MigrationError
from modules.printers.monitors import live_state, mqtt_printer
from modules.system.postgres_backup_service import canonical_tables
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine

MIGRATION = 'python:071-spool-weight-readings'
both = pytest.mark.parametrize('native_engine', [
    'sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)


def seed(conn):
    conn.exec_driver_sql("INSERT INTO printers(id,name) VALUES(701,'Printer 1'),(702,'Printer 2')")
    conn.exec_driver_sql("INSERT INTO filament_library(id,brand,name,material) VALUES(701,'Brand','PLA','PLA')")
    conn.exec_driver_sql("INSERT INTO spools(id,filament_id,remaining_weight_g) VALUES(701,701,900),(702,701,600)")


def readings(conn):
    return conn.exec_driver_sql('SELECT spool_id,kind,printer_id,grams FROM spool_weight_readings ORDER BY id').all()


@pytest.mark.parametrize('dialect,expected', [(sqlite.dialect(), 'REAL'), (postgresql.dialect(), 'DOUBLE PRECISION')])
def test_native_grams_type(dialect, expected):
    migration = import_module('core.schema.migrations.071_spool_weight_readings')
    column = migration._table(migration.TABLE).c.grams
    assert str(CreateColumn(column).compile(dialect=dialect)) == f'grams {expected}'


@both
def test_measurements_preserve_double_precision(native_engine):
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        seed(c)
        for grams in (500.000001, 500.000002, 500.000002):
            record_ams_measurement(sqlalchemy_runner(c), 701, grams, 701)
        assert [row.grams for row in readings(c)] == [500.000001, 500.000002]


@both
def test_fresh_upgrade_repeat_and_adoption(native_engine):
    fresh = bootstrap_database(native_engine)
    assert MIGRATION in fresh['applied']
    assert 'spool_weight_readings' in canonical_tables()
    with native_engine.begin() as c:
        seed(c)
        c.exec_driver_sql('DROP TABLE spool_weight_readings')
        c.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:id'), {'id': MIGRATION})

    upgraded = bootstrap_database(native_engine)
    assert upgraded['applied'] == [MIGRATION]
    assert upgraded['schema_fingerprint'] == fresh['schema_fingerprint']
    with native_engine.begin() as c:
        assert readings(c) == []
        record_ams_measurement(sqlalchemy_runner(c), 701, 750, 701)
    assert bootstrap_database(native_engine)['applied'] == []
    with native_engine.begin() as c:
        c.exec_driver_sql('DROP TABLE odin_schema_migrations')
    adopted = bootstrap_database(native_engine)
    assert MIGRATION in adopted['applied']
    assert adopted['schema_fingerprint'] == fresh['schema_fingerprint']
    with native_engine.connect() as c:
        assert readings(c) == [(701, 'ams', 701, 750)]


@both
def test_adoption_refuses_incomplete_shape(native_engine):
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        c.exec_driver_sql('DROP TABLE spool_weight_readings')
        c.exec_driver_sql('CREATE TABLE spool_weight_readings(id INTEGER PRIMARY KEY)')
        c.execute(text('DELETE FROM odin_schema_migrations WHERE migration_id=:id'), {'id': MIGRATION})
    with pytest.raises(MigrationError):
        bootstrap_database(native_engine)
    with native_engine.connect() as c:
        assert not c.execute(text('SELECT 1 FROM odin_schema_migrations WHERE migration_id=:id'),
                             {'id': MIGRATION}).first()


@both
def test_changed_measurements_and_retirement(native_engine):
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        if c.dialect.name == 'sqlite':
            assert c.exec_driver_sql('PRAGMA foreign_keys').scalar_one() == 1
        seed(c)
        for printer, value in [(701, 12.34), (701, 12.34), (702, 12.34), (701, 12.34), (701, 0)]:
            record_ams_measurement(sqlalchemy_runner(c), 701, value, printer)
            balance = c.exec_driver_sql('SELECT remaining_weight_g,remaining_measured_g,remaining_measured_printer_id,'
                                        'remaining_measured_at FROM spools WHERE id=701').one()
            assert balance[:3] == (value, value, printer)
            assert balance[3] is not None
        expected = [(701, 'ams', 701, pytest.approx(12.34)), (701, 'ams', 702, pytest.approx(12.34)),
                    (701, 'ams', 701, 0)]
        assert readings(c) == expected
        assert c.exec_driver_sql('SELECT recorded_at FROM spool_weight_readings ORDER BY id DESC LIMIT 1').scalar() == balance[3]
        with pytest.raises(IntegrityError), c.begin_nested():
            c.exec_driver_sql("INSERT INTO spool_weight_readings(spool_id,kind,recorded_at) VALUES(701,'manual',CURRENT_TIMESTAMP)")
        c.exec_driver_sql('DELETE FROM printers WHERE id=701')
        assert readings(c) == expected
        c.exec_driver_sql('DELETE FROM spools WHERE id=701')
        assert readings(c) == []


@both
def test_cap_keeps_newest_per_spool(native_engine):
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        seed(c)
        run = sqlalchemy_runner(c)
        record_ams_measurement(run, 702, 50, 701)
        for grams in range(501):
            record_ams_measurement(run, 701, grams, 701)
        assert readings(c) == [(702, 'ams', 701, 50)] + [(701, 'ams', 701, g) for g in range(1, 501)]


@pytest.fixture
def runout_monitor(native_engine, monkeypatch):
    events = []

    @contextmanager
    def database():
        events.append('history')
        raw = native_engine.raw_connection()
        try:
            yield _ConnectionAdapter(raw, native_engine.dialect.name == 'postgresql')
        finally:
            raw.close()

    workers = []

    def thread(**kwargs):
        worker = Thread(**kwargs)
        workers.append(worker)
        return worker

    def finish_writes():
        for worker in workers:
            worker.join(timeout=5)
            assert not worker.is_alive()
        workers.clear()

    monkeypatch.setattr(mqtt_printer, 'Thread', thread)
    monkeypatch.setattr(mqtt_printer, 'get_db', database)
    monkeypatch.setattr(job_timeline, 'for_printer', lambda pid, kind, **kw: events.append(kind))
    monitor = object.__new__(mqtt_printer.PrinterMonitor)
    monitor.printer_id, monitor.name, monitor._current_job_id = 701, 'Test printer', 77
    monitor._state = {'stg_cur': 6}
    yield monitor, events, finish_writes
    finish_writes()


@both
def test_bambu_runout_requires_bound_feeding_slot_and_preserves_pause(native_engine, runout_monitor, caplog):
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        seed(c)
        c.exec_driver_sql('INSERT INTO filament_slots(printer_id,slot_number,assigned_spool_id) VALUES(701,1,702),(701,17,701)')
        record_ams_measurement(sqlalchemy_runner(c), 701, 25, 701)
    monitor, events, finish_writes = runout_monitor

    def pause(ams, *, retained=False):
        events.clear()
        live_state.stage_mqtt(monitor, SimpleNamespace(mqtt_retained=retained), {'gcode_state': 'PAUSE', 'ams': ams})
        monitor._on_state_change('RUNNING', 'PAUSE')
        finish_writes()
        assert events[:2] == ['runout', 'paused']

    live_state.stage_mqtt(monitor, SimpleNamespace(), {'gcode_state': 'RUNNING', 'ams': {'tray_now': '128'}})
    pause({})  # The runout packet may omit the tray that was reported during the print.
    live_state.stage_mqtt(monitor, SimpleNamespace(), {'gcode_state': 'FINISH'})
    pause({})  # A later print cannot inherit the previous print's tray.
    pause({'tray_now': '1'})  # No binding at slot 2.
    pause({'tray_now': '255'})
    pause({'tray_now': '0'}, retained=True)
    with native_engine.begin() as c:
        c.execute(text('UPDATE filament_slots SET tray_observation=:state WHERE slot_number=1'),
                  {'state': '{"pending":true}'})
    pause({'tray_now': '0'})  # The operator has an unresolved tray change.
    with native_engine.begin() as c:
        c.exec_driver_sql('UPDATE filament_slots SET tray_observation=NULL WHERE slot_number=1')
        assert c.exec_driver_sql('SELECT remaining_weight_g,remaining_measured_g FROM spools WHERE id=701').one() == (25, 25)
        record_ams_measurement(sqlalchemy_runner(c), 701, 25, 701)
        assert readings(c) == [(701, 'ams', 701, 25), (701, 'runout', 701, None)]
        c.exec_driver_sql("CREATE UNIQUE INDEX reject_test_runout ON spool_weight_readings(kind) WHERE kind='runout'")
    pause({'tray_now': '0'})  # A real constraint violation on the second runout.
    assert any('runout' in r.getMessage().lower() for r in caplog.records if r.levelname in ('ERROR', 'WARNING'))
    with native_engine.connect() as c:
        assert readings(c) == [(701, 'ams', 701, 25), (701, 'runout', 701, None)]


@pytest.mark.parametrize('native_engine', ['sqlite'], indirect=True)
def test_pause_completes_while_history_writer_is_locked(native_engine, runout_monitor):
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        seed(c)
        c.exec_driver_sql('INSERT INTO filament_slots(printer_id,slot_number,assigned_spool_id) VALUES(701,1,701)')
    monitor, events, finish_writes = runout_monitor
    monitor._feeding_slot = 1

    def pause():
        monitor._on_state_change('RUNNING', 'PAUSE')
        monitor._feeding_slot = 2

    callback = Thread(target=pause)
    try:
        with native_engine.begin() as writer:
            writer.exec_driver_sql('BEGIN IMMEDIATE')
            callback.start()
            callback.join(timeout=2)
            assert not callback.is_alive()
            assert events[:2] == ['runout', 'paused']
    finally:
        callback.join(timeout=5)
        finish_writes()
    assert events == ['runout', 'paused', 'history']
    with native_engine.connect() as c:
        assert readings(c) == [(701, 'runout', 701, None)]


def test_pause_survives_history_worker_start_failure(monkeypatch, caplog):
    events = []
    monitor = object.__new__(mqtt_printer.PrinterMonitor)
    monitor.printer_id, monitor.name, monitor._current_job_id = 701, 'Test printer', 77
    monitor._state, monitor._feeding_slot = {'stg_cur': 6}, 1

    def unavailable():
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(mqtt_printer, 'Thread', lambda **kw: SimpleNamespace(start=unavailable))
    monkeypatch.setattr(job_timeline, 'for_printer', lambda pid, kind, **kw: events.append(kind))
    monitor._on_state_change('RUNNING', 'PAUSE')
    assert events == ['runout', 'paused']
    assert 'runout' in caplog.text.lower()


@pytest.mark.parametrize('unknown', [None, '255'])
def test_pause_keeps_last_running_slot_until_finish(unknown):
    monitor = SimpleNamespace()

    def stage(state, tray):
        live_state.stage_mqtt(monitor, SimpleNamespace(), {'gcode_state': state, 'ams': {'tray_now': tray}})

    stage('RUNNING', '0')
    stage('RUNNING', '128')
    stage('PAUSE', unknown)
    assert monitor._feeding_slot == 17
    stage('FINISH', '128')
    stage('PAUSE', unknown)
    assert monitor._feeding_slot is None


def rack_report(state, source=None, **fields):
    raw = {'gcode_state': state, **fields}
    if source is not None:
        raw['device'] = {'extruder': {'info': [{'id': 0, 'snow': source}]}}
    return raw


def test_captured_rack_feed_sets_the_mounted_position_not_tray_now():
    """Dec 8 2026 capture: tray_now reads 255 then 0 while the printer feeds from the external source at position 8."""
    capture = json.loads((Path(__file__).parents[1] / 'fixtures/telemetry/h3c-external-feed-capture-2026-12-08.json').read_bytes())
    monitor = SimpleNamespace(_identified_h3c=True)
    seen = []
    for row in capture['feed']:
        live_state.stage_mqtt(monitor, SimpleNamespace(mqtt_retained=False), {
            'gcode_state': row['gcode_state'], 'stg_cur': row['stg_cur'], 'ams': {'tray_now': row['tray_now']},
            'device': {'extruder': {'state': row['extruder_state'], 'info': row['extruder_info']}}})
        seen.append((row['gcode_state'], monitor._feeding_slot))
    assert seen == [('FINISH', None), ('PREPARE', None)] + [('RUNNING', 3)] * 2 + [('RUNNING', 8)] * 3


def test_rack_pause_keeps_the_last_mounted_position_until_finish():
    monitor = SimpleNamespace(_identified_h3c=True)

    def stage(raw, retained=False):
        live_state.stage_mqtt(monitor, SimpleNamespace(mqtt_retained=retained), raw)

    stage(rack_report('RUNNING', (32 << 8) | 2))
    stage(rack_report('RUNNING', 248 << 8, ams={'tray_now': '0'}))
    assert monitor._feeding_slot == 8
    stage(rack_report('RUNNING', ams={'tray_now': '4'}))  # tray_now alone names nothing on a rack
    stage(rack_report('PAUSE', 255 << 8))                  # a runout can report no source before the pause is handled
    stage(rack_report('PAUSE'))
    assert monitor._feeding_slot == 8
    stage(rack_report('PAUSE', 'bad'))
    assert monitor._feeding_slot is None
    stage(rack_report('RUNNING', (32 << 8) | 6))
    assert monitor._feeding_slot == 7
    stage(rack_report('RUNNING', (32 << 8) | 5), retained=True)
    assert monitor._feeding_slot is None
    stage(rack_report('RUNNING', (32 << 8) | 6))
    stage(rack_report('FINISH', (32 << 8) | 6))
    stage(rack_report('PAUSE', 255 << 8))
    assert monitor._feeding_slot is None


@both
def test_rack_runout_is_recorded_for_the_spool_bound_to_the_mounted_position(native_engine, runout_monitor):
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        seed(c)
        c.exec_driver_sql('INSERT INTO filament_slots(printer_id,slot_number,assigned_spool_id) VALUES(701,1,702),(701,8,701)')
    monitor, events, finish_writes = runout_monitor
    monitor._identified_h3c = True
    live_state.stage_mqtt(monitor, SimpleNamespace(), rack_report('RUNNING', 248 << 8, ams={'tray_now': '0'}))
    live_state.stage_mqtt(monitor, SimpleNamespace(), rack_report('PAUSE', 255 << 8, ams={'tray_now': '255'}))
    monitor._on_state_change('RUNNING', 'PAUSE')
    finish_writes()
    assert events[:2] == ['runout', 'paused']
    with native_engine.connect() as c:
        assert readings(c) == [(701, 'runout', 701, None)]


@both
def test_repause_with_confirmed_tray_records_one_runout_until_next_reading(native_engine, runout_monitor):
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        seed(c)
        c.execute(text('INSERT INTO filament_slots(printer_id,slot_number,assigned_spool_id,tray_observation) '
                       'VALUES(701,1,701,:state)'), {'state': '{"pending":false}'})
    monitor, _, finish_writes = runout_monitor
    monitor._feeding_slot = 1

    def pause():
        monitor._on_state_change('RUNNING', 'PAUSE')
        finish_writes()

    pause()
    with native_engine.connect() as c:
        assert readings(c) == [(701, 'runout', 701, None)]
    monitor._on_state_change('PAUSE', 'RUNNING')
    pause()
    with native_engine.begin() as c:
        assert readings(c) == [(701, 'runout', 701, None)]
        record_ams_measurement(sqlalchemy_runner(c), 701, 25, 701)
    monitor._on_state_change('PAUSE', 'RUNNING')
    pause()
    with native_engine.connect() as c:
        assert readings(c) == [(701, 'runout', 701, None), (701, 'ams', 701, 25), (701, 'runout', 701, None)]


@both
def test_failed_history_insert_rolls_back_measurement(native_engine):
    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        seed(c)
        record_ams_measurement(sqlalchemy_runner(c), 701, 60, 701)
        c.exec_driver_sql('CREATE UNIQUE INDEX refuse_test_reading ON spool_weight_readings(spool_id)')
        columns = ('SELECT remaining_weight_g,remaining_measured_g,remaining_measured_printer_id,'
                   'remaining_measured_at FROM spools WHERE id=701')
        before = c.exec_driver_sql(columns).one()
    with pytest.raises(IntegrityError), native_engine.begin() as c:
        record_ams_measurement(sqlalchemy_runner(c), 701, 40, 702)
    with native_engine.connect() as c:
        assert c.exec_driver_sql(columns).one() == before
        assert readings(c) == [(701, 'ams', 701, 60)]


@pytest.mark.parametrize('native_engine', ['sqlite'], indirect=True)
def test_backup_restore_retains_history(native_engine):
    from modules.system.backup_service import (
        apply_pending_restore, create_online_backup, finalize_pending_restore, stage_restore,
    )

    bootstrap_database(native_engine)
    with native_engine.begin() as c:
        seed(c)
        record_ams_measurement(sqlalchemy_runner(c), 701, 85, 701)
    url = str(native_engine.url)
    archive, _ = create_online_backup(url)
    with native_engine.begin() as c:
        record_ams_measurement(sqlalchemy_runner(c), 701, 20, 701)
    native_engine.dispose()
    stage_restore(archive, url)
    apply_pending_restore(url, pid_file=None)
    assert bootstrap_database(native_engine)['applied'] == []
    assert finalize_pending_restore(url, pid_file=None)['status'] == 'restored'
    with native_engine.connect() as c:
        assert readings(c) == [(701, 'ams', 701, 85)]
