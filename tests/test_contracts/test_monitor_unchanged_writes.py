"""Count actual monitor writes on both native schemas, including raw daemon cursors."""
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text

from core import db_utils
from core.printer_display_facts import ATTENTION_PREFIX
from core.printer_identity_audit import observe_printer_identity
from core.schema import bootstrap_database
from modules.notifications import job_events
from modules.printers.monitors import anycubic_lan_monitor, mqtt_monitor, mqtt_printer, mqtt_status
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine  # noqa: F401


pytestmark = pytest.mark.parametrize(
    'native_engine', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)], indirect=True)


@pytest.fixture
def printer(native_engine, monkeypatch):
    bootstrap_database(native_engine)
    with native_engine.begin() as conn:
        conn.execute(text("INSERT INTO printers(id,name,model,gcode_state,print_stage,slot_count) "
                          "VALUES(9,'Fixture','Unknown','RUNNING','Printing',4)"))
    for module in (anycubic_lan_monitor, mqtt_monitor, db_utils):
        monkeypatch.setattr(module, 'engine', native_engine)
    return native_engine


@pytest.fixture
def writes(printer, monkeypatch):
    statements = []

    def record(statement):
        if statement.lstrip().upper().startswith(('UPDATE', 'INSERT', 'DELETE')):
            statements.append(' '.join(statement.split()))

    def trace(conn, cursor, statement, *args):
        record(statement)

    execute = db_utils._CursorAdapter.execute

    def trace_raw(cursor, statement, parameters=None):
        record(statement)
        return execute(cursor, statement, parameters)

    monkeypatch.setattr(db_utils._CursorAdapter, 'execute', trace_raw)
    event.listen(printer, 'before_cursor_execute', trace)
    try:
        yield statements
    finally:
        event.remove(printer, 'before_cursor_execute', trace)


def test_identity_skips_unchanged_and_protected_values(printer, writes):
    def observe(model, only_unset=False):
        writes.clear()
        with printer.begin() as conn:
            return observe_printer_identity(conn, 9, 'model', model, only_unset=only_unset)

    assert observe('A', only_unset=True)
    assert not observe('A', only_unset=True)
    assert writes == []
    assert not observe('A')
    assert writes == []
    assert not observe('B', only_unset=True)
    assert writes == []
    assert observe('B')
    assert writes[0].startswith('UPDATE printers SET id=id WHERE')
    assert writes[1].startswith('UPDATE printers SET model=')
    assert len(writes) == 3 and writes[2].startswith('INSERT INTO audit_logs')
    with printer.connect() as conn:
        assert conn.execute(text("SELECT model FROM printers WHERE id=9")).scalar_one() == 'B'
        details = conn.execute(text("SELECT CAST(details AS TEXT) FROM audit_logs WHERE entity_id=9 "
                                    "AND action='printer.observed_config_changed' ORDER BY id")).scalars()
        assert [json.loads(d) for d in details] == [
            {'field': 'model', 'old': 'Unknown', 'new': 'A'}, {'field': 'model', 'old': 'A', 'new': 'B'}]


@pytest.fixture
def monitor_sql(printer, monkeypatch):
    statements = []
    execute = db_utils._CursorAdapter.execute

    def trace(cursor, statement, parameters=None):
        if not statement.startswith('PRAGMA'):
            statements.append(' '.join(statement.split()))
        return execute(cursor, statement, parameters)

    monkeypatch.setattr(db_utils._CursorAdapter, 'execute', trace)
    return statements


def test_bed_rechecks_under_lock_then_skips_configured_bed(printer, monitor_sql):
    with printer.begin() as conn:
        conn.execute(text("UPDATE printers SET machine_type='H2D' WHERE id=9"))
    with db_utils.get_db() as conn:
        assert not observe_printer_identity(conn, 9, 'machine_type', 'H2D')
        monitor_sql.clear()
        mqtt_status.observe_bambu_bed(conn, 9, 'H2D', (350, 320))
        conn.commit()
        first = monitor_sql.copy()
        monitor_sql.clear()
        mqtt_status.observe_bambu_bed(conn, 9, 'H2D', (350, 320))
        assert monitor_sql == ['SELECT bed_x_mm,bed_y_mm FROM printers WHERE id=?']
    assert first[1].startswith('SELECT details FROM audit_logs')
    assert first[:6] == [monitor_sql[0], first[1], 'UPDATE printers SET id=id WHERE id=?',
                         'SAVEPOINT observed_bed', monitor_sql[0], first[1]]
    assert first[6].startswith('UPDATE printers SET bed_x_mm=')
    assert first[7].startswith('INSERT INTO audit_logs')
    assert first[8:] == ['RELEASE SAVEPOINT observed_bed']
    with printer.connect() as conn:
        assert conn.execute(text('SELECT bed_x_mm,bed_y_mm FROM printers WHERE id=9')).one() == (350, 320)
        details = conn.execute(text("SELECT CAST(details AS TEXT) FROM audit_logs WHERE entity_id=9 "
                                    "AND action='printer.observed_config_changed'")).scalar_one()
        assert json.loads(details) == {'_writer': 'system', 'field': 'bed_size', 'old': None, 'new': [350, 320]}


def test_bed_and_audit_rollback_with_caller(printer):
    with printer.begin() as conn:
        conn.execute(text("UPDATE printers SET machine_type='H2D' WHERE id=9"))
    with db_utils.get_db() as conn:
        assert not observe_printer_identity(conn, 9, 'machine_type', 'H2D')
        mqtt_status.observe_bambu_bed(conn, 9, 'H2D', (350, 320))
        if printer.dialect.name == 'sqlite':
            assert conn.in_transaction
        bed = 'SELECT bed_x_mm,bed_y_mm FROM printers WHERE id=9'
        audits = "SELECT count(*) FROM audit_logs WHERE entity_id=9 AND action='printer.observed_config_changed'"
        assert conn.execute(bed).fetchone() == (350, 320)
        assert conn.execute(audits).fetchone()[0] == 1
        conn.rollback()
        assert conn.execute(bed).fetchone() == (None, None)
        assert conn.execute(audits).fetchone()[0] == 0


def test_heartbeat_locks_before_bed_savepoint(printer, monitor_sql, monkeypatch):
    with printer.begin() as conn:
        conn.execute(text("UPDATE printers SET model='H2D',machine_type='H2D' WHERE id=9"))
    from tests.test_contracts.test_cert_A_harness import bind_engine
    bind_engine(monkeypatch, printer)
    monkeypatch.setattr('core.db_compat.IS_SQLITE', printer.dialect.name == 'sqlite')
    monkeypatch.setattr(mqtt_printer, 'mqtt_republish', None)
    monkeypatch.setattr(mqtt_printer, 'ws_push', lambda *args, **kwargs: None)
    monitor = mqtt_printer.PrinterMonitor(9, 'Fixture', '127.0.0.1', 'fixture', '')
    monitor._on_status(SimpleNamespace(raw_data={'print': {'printer_type': 'H2D', 'gcode_state': 'IDLE'}}))
    start = monitor_sql.index('SAVEPOINT observed_bed')
    assert monitor_sql[start - 3].startswith('SELECT bed_x_mm,bed_y_mm')
    assert monitor_sql[start - 2].startswith('SELECT details FROM audit_logs')
    assert monitor_sql[start - 1] == 'UPDATE printers SET id=id WHERE id=?'
    assert monitor_sql[start + 1] == monitor_sql[start - 3]


def test_operator_cleared_bed_skips_lock_and_savepoint(printer, monitor_sql):
    with printer.begin() as conn:
        conn.execute(text("INSERT INTO audit_logs(action,entity_type,entity_id,details) "
                          "VALUES('printer.updated','printer',9,:details)"),
                     {'details': json.dumps({'fields_mean': 'changed', 'fields': ['bed_x_mm', 'bed_y_mm']})})
    with db_utils.get_db() as conn:
        mqtt_status.observe_bambu_bed(conn, 9, 'H2D', (350, 320))
    assert len(monitor_sql) == 2
    assert monitor_sql[0].startswith('SELECT bed_x_mm,bed_y_mm')
    assert monitor_sql[1].startswith('SELECT details FROM audit_logs')


def edit_before_lock(monkeypatch, printer, statement):
    lock = mqtt_status.lock_printer_identity

    def edit_then_lock(conn, printer_id):
        with printer.begin() as operator:
            operator.execute(text(statement), {'id': printer_id})
        lock(conn, printer_id)

    monkeypatch.setattr(mqtt_status, 'lock_printer_identity', edit_then_lock)


def test_bed_keeps_operator_edit_before_lock(printer, monitor_sql, monkeypatch):
    edit_before_lock(monkeypatch, printer, 'UPDATE printers SET bed_x_mm=300,bed_y_mm=310 WHERE id=:id')
    with db_utils.get_db() as conn:
        mqtt_status.observe_bambu_bed(conn, 9, 'H2D', (350, 320))
        conn.commit()
        assert conn.execute('SELECT bed_x_mm,bed_y_mm FROM printers WHERE id=9').fetchone() == (300, 310)
    assert [sql for sql in monitor_sql if sql.startswith(('UPDATE', 'INSERT', 'DELETE'))] == [
        'UPDATE printers SET id=id WHERE id=?']


def test_p3c_keeps_operator_edit_before_lock(printer, monitor_sql, monkeypatch):
    with printer.begin() as conn:
        conn.execute(text("UPDATE printers SET model='P3C' WHERE id=9"))
    edit_before_lock(monkeypatch, printer, "UPDATE printers SET model='Bench 2' WHERE id=:id")
    with db_utils.get_db() as conn:
        mqtt_status.replace_p3c_model(conn, 9, 'P1S')
        conn.commit()
        assert conn.execute('SELECT model FROM printers WHERE id=9').fetchone()[0] == 'Bench 2'
    assert [sql for sql in monitor_sql if sql.startswith(('UPDATE', 'INSERT', 'DELETE'))] == [
        'UPDATE printers SET id=id WHERE id=?']


def test_p3c_replacement_checks_model_under_lock(printer, monitor_sql):
    with printer.begin() as conn:
        conn.execute(text("UPDATE printers SET machine_type='P1S',model='P3C' WHERE id=9"))
    with db_utils.get_db() as conn:
        assert not observe_printer_identity(conn, 9, 'machine_type', 'P1S')
        monitor_sql.clear()
        mqtt_status.replace_p3c_model(conn, 9, 'P1S')
        conn.commit()
    read = 'SELECT model FROM printers WHERE id=?'
    assert monitor_sql[:3] == [read, 'UPDATE printers SET id=id WHERE id=?', read]
    with printer.connect() as conn:
        assert conn.execute(text('SELECT model FROM printers WHERE id=9')).scalar_one() == 'P1S'


def test_corrected_p3c_model_skips_lock(printer, monitor_sql):
    with printer.begin() as conn:
        conn.execute(text("UPDATE printers SET model='P1S' WHERE id=9"))
    with db_utils.get_db() as conn:
        mqtt_status.replace_p3c_model(conn, 9, 'P1S')
    assert monitor_sql == ['SELECT model FROM printers WHERE id=?']


def test_product_reply_locks_for_nozzles_after_skipping_corrected_model(printer, monitor_sql):
    with printer.begin() as conn:
        conn.execute(text("UPDATE printers SET machine_type='A1 Mini',model='Bench 2' WHERE id=9"))
    monitor = mqtt_printer.PrinterMonitor(9, 'Fixture', '127.0.0.1', 'fixture', '')
    monitor._stored_models = ('P3C',)
    monitor._on_product_name('Bambu Lab A1 mini', monitor._connection_generation)
    read = next(i for i, sql in enumerate(monitor_sql) if sql.startswith('SELECT installed_nozzles'))
    assert monitor_sql[read - 2:read] == ['SELECT model FROM printers WHERE id=?',
                                         'UPDATE printers SET id=id WHERE id=?']


def test_product_reply_merges_pending_nozzles_under_lock(printer, monitor_sql):
    with printer.begin() as conn:
        conn.execute(text("UPDATE printers SET machine_type='H3C' WHERE id=9"))
    monitor = mqtt_printer.PrinterMonitor(9, 'Fixture', '127.0.0.1', 'fixture', '')
    monitor._pending_installed_nozzles = {16: {'side': 'rack', 'nozzle_id': 16, 'position': 1}}
    monitor._on_product_name('H3C', monitor._connection_generation)
    read = next(i for i, sql in enumerate(monitor_sql) if sql.startswith('SELECT installed_nozzles'))
    assert monitor_sql[read - 1] == 'UPDATE printers SET id=id WHERE id=?'
    assert any(sql.startswith('UPDATE printers SET installed_nozzles=') for sql in monitor_sql[read + 1:])
    monitor_sql.clear()
    monitor._on_product_name('H3C', monitor._connection_generation)
    assert not any(sql.startswith(('UPDATE', 'INSERT', 'DELETE')) for sql in monitor_sql)


@pytest.mark.parametrize('source', ['bambu', 'events'])
def test_progress_only_remembers_committed_values_per_job(printer, writes, monkeypatch, source):
    with printer.begin() as conn:
        conn.execute(text("INSERT INTO printers(id,name) VALUES(10,'Other')"))
        conn.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) VALUES "
                          "(91,9,'running',CURRENT_TIMESTAMP),(92,10,'running',CURRENT_TIMESTAMP)"))
    monitor = mqtt_printer.PrinterMonitor(9, 'Fixture', '127.0.0.1', 'fixture', '')
    monkeypatch.setattr(mqtt_printer, 'time', SimpleNamespace(time=lambda: 100))
    monkeypatch.setattr(job_events, '_last_committed_progress', {}, raising=False)

    def report(job, progress, remaining, layer):
        writes.clear()
        if source == 'events':
            job_events.update_job_progress(job, progress, remaining, layer)
        else:
            monitor._current_job_id = job
            monitor._state = dict(mc_percent=progress, mc_remaining_time=remaining, layer_num=layer)
            monitor._update_progress()
        with printer.connect() as conn:
            return conn.execute(text("SELECT progress_percent,remaining_minutes,current_layer "
                                     "FROM print_jobs WHERE id=:job"), {'job': job}).one()

    with monkeypatch.context() as patch:
        def refuse(conn):
            conn.rollback()
            raise RuntimeError('commit refused')
        patch.setattr(db_utils._ConnectionAdapter, 'commit', refuse)
        report(91, 0, 20, 1)
        assert len(writes) == 1
        assert monitor._last_progress_update == 0
    assert report(91, 0, 20, 1) == (0, 20, 1)
    assert len(writes) == 1
    monitor._last_progress_update = 0
    assert report(91, 0, 20, 1) == (0, 20, 1)
    assert writes == []
    if source == 'bambu':
        assert monitor._last_progress_update == 100
    for values in [(1, 20, 1), (1, 19, 1), (1, 19, 2)]:
        assert report(91, *values) == values
        assert len(writes) == 1 and writes[0].startswith('UPDATE print_jobs')
    assert report(92, 1, 19, 2) == (1, 19, 2)
    assert len(writes) == 1
    if source == 'events':
        assert report(91, 1, 19, 2) == (1, 19, 2)
        assert writes == []
        # Fill to the limit, then a new job clears the cache after its first commit.
        cache = job_events._last_committed_progress
        cache.update(dict.fromkeys(range(100, 354), (0, 0, 0)))
        assert len(cache) == 256
        with printer.begin() as conn:
            conn.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) "
                              "VALUES(93,9,'running',CURRENT_TIMESTAMP)"))
        assert report(93, 0, 20, 1) == (0, 20, 1)
        assert not job_events._last_committed_progress


@pytest.mark.parametrize('source', ['bambu', 'events'])
def test_progress_rewrites_after_one_minute_since_commit(printer, writes, monkeypatch, source):
    with printer.begin() as conn:
        conn.execute(text("INSERT INTO print_jobs(id,printer_id,status,started_at) "
                          "VALUES(91,9,'running',CURRENT_TIMESTAMP)"))
    now = 100
    module = mqtt_printer if source == 'bambu' else job_events
    monkeypatch.setattr(module, 'monotonic', lambda: now, raising=False)
    monkeypatch.setattr(job_events, '_last_committed_progress', {})
    monitor = mqtt_printer.PrinterMonitor(9, 'Fixture', '127.0.0.1', 'fixture', '')
    monitor._current_job_id = 91
    monitor._state = dict(mc_percent=10, mc_remaining_time=20, layer_num=3)

    def report():
        writes.clear()
        if source == 'bambu':
            monitor._update_progress()
        else:
            job_events.update_job_progress(91, 10, 20, 3)

    report()
    assert len(writes) == 1
    with printer.begin() as conn:
        conn.execute(text("UPDATE print_jobs SET progress_percent=0 WHERE id=91"))
    now += 59
    report()
    assert writes == []
    now += 2
    report()
    assert len(writes) == 1 and writes[0].startswith('UPDATE print_jobs')
    with printer.connect() as conn:
        assert conn.execute(text("SELECT progress_percent FROM print_jobs WHERE id=91")).scalar_one() == 10


@pytest.mark.parametrize('source', ['bambu', 'anycubic'])
def test_offline_rechecks_live_state_and_attention(printer, writes, source):
    if source == 'bambu':
        daemon = object.__new__(mqtt_monitor.MQTTMonitorDaemon)
    else:
        monitor = anycubic_lan_monitor.AnycubicLANMonitorThread(9, 'Fixture', '127.0.0.1')

    def offline():
        writes.clear()
        if source == 'bambu':
            daemon._persist_offline(9)
        else:
            monitor._offline()
            assert monitor._marked_offline
        with printer.connect() as conn:
            assert conn.execute(text("SELECT gcode_state,print_stage FROM printers WHERE id=9")).one() == (
                'OFFLINE', 'Offline')

    offline()
    offline()
    assert writes == []
    if source == 'bambu':
        params = {'key': f'{ATTENTION_PREFIX}9'}
        with printer.begin() as conn:
            conn.execute(text("INSERT INTO system_config(key,value) VALUES(:key,'1')"), params)
        offline()
        assert len(writes) == 2 and writes[0].startswith('UPDATE printers')
        assert writes[1].startswith('DELETE FROM system_config')
        with printer.connect() as conn:
            assert conn.execute(text("SELECT 1 FROM system_config WHERE key=:key"), params).first() is None
    for state, stage in [('RUNNING', 'Offline'), ('OFFLINE', 'Printing')]:
        with printer.begin() as conn:
            conn.execute(text("UPDATE printers SET gcode_state=:state,print_stage=:stage WHERE id=9"),
                         {'state': state, 'stage': stage})
        offline()
        assert writes[0].startswith('UPDATE printers')
        if source == 'bambu':
            assert len(writes) == 2 and writes[1].startswith('DELETE FROM system_config')
        else:
            assert len(writes) == 1


def test_slot_repeats_preserve_edits_and_missing_colour(printer, writes):
    def report(material, rgb=None):
        writes.clear()
        anycubic_lan_monitor.sync_slots(9, [{'id': 0, 'slots': [{'index': 0, 'type': material, 'color': rgb}]}])
        with printer.connect() as conn:
            assert conn.execute(text("SELECT slot_count FROM printers WHERE id=9")).scalar_one() == 1
            return conn.execute(text("SELECT filament_type,color,color_hex,reported_type,reported_color_hex,"
                                     "edited_at FROM filament_slots WHERE printer_id=9 AND slot_number=1")).one()

    red = [255, 0, 0]
    assert report('PLA', red) == ('PLA', 'PLA', 'FF0000', 'PLA', 'FF0000', None)
    report('PLA', red)
    assert writes == []
    with printer.begin() as conn:
        conn.execute(text("UPDATE printers SET slot_count=4 WHERE id=9"))
    report('PLA', red)
    assert len(writes) == 1 and writes[0].startswith('UPDATE printers SET slot_count')
    assert report('PETG') == ('PETG', 'PETG', 'FF0000', 'PETG', None, None)
    assert len(writes) == 1 and writes[0].startswith('UPDATE filament_slots')
    report('PETG')
    assert writes == []
    with printer.begin() as conn:
        conn.execute(text("UPDATE filament_slots SET color='Blue',color_hex='0000FF',edited_at=CURRENT_TIMESTAMP "
                          "WHERE printer_id=9 AND slot_number=1"))
    edited = report('PETG')
    assert edited.color == 'Blue' and edited.edited_at is not None and writes == []
    assert report('PLA') == ('PLA', 'PLA', None, 'PLA', None, None)
    assert len(writes) == 1 and writes[0].startswith('UPDATE filament_slots')
    assert report('') == ('empty', None, None, 'EMPTY', None, None)
    report('')
    assert writes == []
