"""Stale recovery gives the operator one warning per timelapse and cause per day."""
import logging
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock, call

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import sessionmaker

from core.db_compat import sql
from modules.archives import timelapse_refusals
from tests.test_contracts.test_cert_E_notif_postgres import pg_engine
from tests.test_contracts.test_timelapse_encoder_publication import encoder, encode
from tests.test_contracts.test_timelapse_frame_publication import frame_writer, review_db, owned_runtime


@pytest.fixture(autouse=True)
def fresh_warnings(monkeypatch):
    monkeypatch.setattr(timelapse_refusals, '_recent', OrderedDict())


@pytest.mark.parametrize(('reason', 'change'), [
    ('job_missing', 'UPDATE timelapses SET print_job_id=NULL'),
    ('owner_unresolved', 'UPDATE timelapses SET ownership_operation_id=NULL'),
    ('owner_unresolved', "UPDATE print_files SET org_id=2 WHERE id=111"),
    ('printer_inactive', 'UPDATE printers SET is_active=FALSE WHERE id=77'),
    ('timelapse_disabled', 'UPDATE printers SET timelapse_enabled=FALSE WHERE id=77'),
    ('audience_changed', 'UPDATE printers SET shared=TRUE WHERE id=77'),
    ('print_file_changed', 'UPDATE jobs SET print_file_id=NULL WHERE id=444'),
    ('timelapse_changed', "UPDATE timelapses SET filename='other.mp4'"),
    ('ticket_invalid', "UPDATE timelapses SET ownership_operation_id='invalid'"),
    ('frame_mismatch', None),
    ('insufficient_frames', None),
    ('media_guard_unavailable', None),
])
def test_stale_row_logs_each_refusal_once(frame_writer, review_db, reason, change, caplog):
    writer, tid, root, nonce = frame_writer
    review_db.execute(text("UPDATE jobs SET status='completed' WHERE id=444"))
    if change:
        review_db.execute(text(change))
    if reason == 'frame_mismatch':
        (root / str(tid)).mkdir()
    if reason == 'media_guard_unavailable':
        (root / '.locks').touch()
    review_db.commit()
    writer.finalize_stale_timelapses()
    writer.finalize_stale_timelapses()
    warning = f'Timelapse {tid} encode refused: {reason}'
    assert [r.levelno for r in caplog.records if r.getMessage() == warning] == [logging.WARNING]
    expected_status = 'failed' if reason == 'insufficient_frames' else 'capturing'
    assert review_db.execute(text('SELECT status FROM timelapses WHERE id=:id'), {'id': tid}).scalar_one() == expected_status


@pytest.mark.parametrize('reason', ['job_not_terminal', 'retirement_pending'])
@pytest.mark.parametrize(('age', 'should_warn'), [('-1 hour', False), ('-4 days', True)])
@pytest.mark.parametrize('entry_point', ['finalizer', 'encoder'])
def test_normal_refusals_warn_only_for_old_captures(frame_writer, review_db, caplog, reason, age, should_warn, entry_point):
    writer, tid, _, nonce = frame_writer
    if reason == 'retirement_pending':
        review_db.execute(text("UPDATE jobs SET status='completed' WHERE id=444"))
        review_db.execute(text("UPDATE timelapses SET retirement_operation_id='pending' WHERE id=:id"), {'id': tid})
    review_db.execute(text(f"UPDATE timelapses SET created_at={sql.now_offset(age)} WHERE id=:id"), {'id': tid})
    review_db.commit()

    for _ in range(2):
        if entry_point == 'finalizer':
            writer.finalize_stale_timelapses()
        else:
            assert not writer.encode_timelapse(tid, printer_id=77, nonce=nonce, job_id=444)
    assert caplog.messages == ([f'Timelapse {tid} encode refused: {reason}'] if should_warn else [])


def test_encoder_calls_match_base_recovery(frame_writer, review_db, monkeypatch):
    writer, tid, _, nonce = frame_writer
    review_db.execute(text("UPDATE jobs SET status='completed' WHERE id=444"))
    review_db.execute(text("INSERT INTO jobs(id,item_name,printer_id,status) VALUES(445,'Running',77,'printing')"))
    review_db.execute(text(
        "INSERT INTO timelapses(printer_id,filename,status,print_job_id,ownership_operation_id,retirement_operation_id) "
        "VALUES(77,'running.mp4','capturing',445,'running',NULL),"
        "(77,'missing.mp4','encoding',NULL,'missing',NULL),"
        "(77,'retiring.mp4','encoding',444,'retiring','pending'),"
        "(77,'unresolved.mp4','capturing',444,NULL,NULL),"
        "(77,'ready.mp4','ready',444,'ready',NULL)"
    ))
    review_db.commit()

    # The original recovery query was followed by a string-ticket check in Python.
    rows = review_db.execute(text(
        "SELECT t.id,t.printer_id,t.print_job_id,t.ownership_operation_id "
        "FROM timelapses t JOIN jobs j ON j.id=t.print_job_id "
        "WHERE t.status IN ('capturing','encoding') AND j.status IN ('completed','failed','cancelled') "
        "AND t.retirement_operation_id IS NULL"
    ))
    expected = [call(row_id, printer_id=pid, nonce=ticket, job_id=jid)
                for row_id, pid, jid, ticket in rows if type(ticket) is str]
    assert expected == [call(tid, printer_id=77, nonce=nonce, job_id=444)]
    encode_spy = Mock()
    monkeypatch.setattr(writer, 'encode_timelapse', encode_spy)
    writer.finalize_stale_timelapses()
    assert encode_spy.call_args_list == expected


def test_refusal_clock_is_per_id_and_reason_and_expires_at_24h(monkeypatch, caplog):
    clock = [0]
    monkeypatch.setattr(timelapse_refusals, 'monotonic', lambda: clock[0])
    warn = timelapse_refusals.warn_refusal
    warn(1, 'job_missing')
    warn(2, 'job_missing')
    warn(1, 'frame_mismatch')
    clock[0] = 86399
    warn(1, 'job_missing')
    clock[0] += 1
    warn(1, 'job_missing')
    assert caplog.messages == ['Timelapse 1 encode refused: job_missing', 'Timelapse 2 encode refused: job_missing',
                               'Timelapse 1 encode refused: frame_mismatch', 'Timelapse 1 encode refused: job_missing']


def test_refusal_clock_is_per_action(caplog):
    for _ in range(2):
        timelapse_refusals.warn_refusal(1, 'job_missing', action='capture')
        timelapse_refusals.warn_refusal(1, 'job_missing')
    assert caplog.messages == ['Timelapse 1 capture refused: job_missing',
                               'Timelapse 1 encode refused: job_missing']


def test_concurrent_refusals_expire_and_log_each_key_once(monkeypatch, caplog):
    clock = [0]
    monkeypatch.setattr(timelapse_refusals, 'monotonic', lambda: clock[0])
    keys = [(tid, reason) for tid in range(10) for reason in ('job_missing', 'frame_mismatch')]
    for key in keys:
        timelapse_refusals.warn_refusal(*key)
    clock[0] = 86400
    caplog.clear()
    together = Barrier(16)
    def warn_all():
        together.wait(timeout=5)
        for key in keys:
            timelapse_refusals.warn_refusal(*key)
    with ThreadPoolExecutor(max_workers=16) as pool:
        attempts = [pool.submit(warn_all) for _ in range(16)]
        for attempt in attempts:
            attempt.result(timeout=5)
    assert Counter(caplog.messages) == Counter(f'Timelapse {tid} encode refused: {reason}' for tid, reason in keys)


@pytest.mark.parametrize('fault', ['clock', 'logger'])
def test_refusal_diagnostic_errors_return_false(monkeypatch, fault):
    broken = Mock(side_effect=RuntimeError('Diagnostic unavailable'))
    if fault == 'clock':
        monkeypatch.setattr(timelapse_refusals, 'monotonic', broken)
    else:
        monkeypatch.setattr(timelapse_refusals.log, 'warning', broken)
    assert timelapse_refusals.warn_refusal(1, 'job_missing') is False
    broken.assert_called_once()


@pytest.mark.parametrize('database', ['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)])
def test_finalizer_skips_missing_job_without_any_write(request, database, monkeypatch, caplog):
    from modules.archives import timelapse_capture
    engine = (request.getfixturevalue('pg_engine') if database == 'postgresql'
              else request.getfixturevalue('review_db').get_bind())
    monkeypatch.setattr('core.db_compat.IS_SQLITE', database == 'sqlite')
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO printers(id,name) VALUES(791,'Unassigned')"))
        conn.execute(text("INSERT INTO timelapses(id,printer_id,filename,status) VALUES(791,791,'old.mp4','encoding')"))
    monkeypatch.setattr(timelapse_capture, 'SessionLocal', sessionmaker(bind=engine))
    statements = []
    def observe(conn, cursor, statement, parameters, context, many):
        statements.append(statement.split()[0].upper())
    event.listen(engine, 'before_cursor_execute', observe)
    try:
        timelapse_capture.finalize_stale_timelapses()
        timelapse_capture.finalize_stale_timelapses()
    finally:
        event.remove(engine, 'before_cursor_execute', observe)
    assert statements == ['SELECT', 'SELECT']
    assert caplog.messages.count('Timelapse 791 encode refused: job_missing') == 1


def test_missing_printer_and_invalid_lifetime_have_separate_warnings(frame_writer, review_db, caplog):
    writer, tid, root, nonce = frame_writer
    review_db.execute(text("UPDATE jobs SET status='completed' WHERE id=444"))
    review_db.commit()
    for _ in range(2):
        assert not writer.encode_timelapse(tid, printer_id=999, nonce=nonce, job_id=444)
        assert not writer.encode_timelapse(tid, printer_id=77, nonce='0'*32, job_id=444)
    for reason in ('printer_missing', 'owner_unresolved'):
        assert caplog.messages.count(f'Timelapse {tid} encode refused: {reason}') == 1


@pytest.mark.parametrize('reason', ['inventory_limit', 'file_io', 'database_unavailable', 'encode_unconfirmed'])
def test_inventory_and_runtime_failures(frame_writer, review_db, caplog, monkeypatch, reason):
    from sqlalchemy.exc import OperationalError
    from modules.archives import timelapse_encode as module

    writer, tid, root, nonce = frame_writer
    review_db.execute(text("UPDATE jobs SET status='completed' WHERE id=444"))
    review_db.commit()
    if reason == 'inventory_limit':
        monkeypatch.setattr(module, 'MAX_OBJECTS', 1)
        (root / 'frames_first').touch()
        (root / 'frames_second').touch()
    else:
        error = {'file_io': OSError(), 'database_unavailable': OperationalError(None, None, None),
                 'encode_unconfirmed': RuntimeError()}[reason]
        def unavailable(*args):
            raise error
        monkeypatch.setattr(module.EncodeJournal, 'zero_snapshot', unavailable)
    writer.finalize_stale_timelapses()
    writer.finalize_stale_timelapses()
    assert caplog.messages.count(f'Timelapse {tid} encode refused: {reason}') == 1


@pytest.mark.parametrize('reason', ['worker_start_failed', 'worker_result_unconfirmed'])
def test_worker_error_and_uncertain_resume(encoder, monkeypatch, caplog, reason):
    from types import SimpleNamespace
    writer, tid, root, nonce, module, _ = encoder
    def failed(*args, **kwargs):
        if reason == 'worker_start_failed':
            raise module.OwnedGroupStartupError(SimpleNamespace(retire=lambda: None), None)
        raise ValueError('Synthetic unconfirmed media result')
    monkeypatch.setattr(module, 'OwnedSenderGroup' if reason == 'worker_start_failed' else 'complete_media_transport', failed)
    assert not encode(encoder)
    assert caplog.messages.count(f'Timelapse {tid} encode refused: {reason}') == 1
    writer.finalize_stale_timelapses()
    writer.finalize_stale_timelapses()
    assert caplog.messages.count(f'Timelapse {tid} encode refused: phase_uncertain') == 1


@pytest.mark.parametrize('reason', [
    'unknown_authority', 'ownership_changed', 'unsafe_path', 'unsupported_platform',
    'object_changed', 'file_io', 'phase_uncertain', 'manifest_limit', 'writer_active',
])
def test_blocked_encode_keeps_its_recorded_reason(encoder, review_db, monkeypatch, caplog, reason):
    writer, tid, root, nonce, module, _ = encoder
    def stop(self, identifier):
        raise RuntimeError('Stop after admission')
    monkeypatch.setattr(module.EncodeJournal, 'work', stop)
    assert not encode(encoder)
    # Each sweep now ends the blocked operation. Never rewrite a terminal row.
    review_db.execute(text("UPDATE timelapse_publications SET state='blocked',reason_code=:reason WHERE kind='encode'"),
                      {'reason': reason})
    review_db.commit()
    writer.finalize_stale_timelapses()
    writer.finalize_stale_timelapses()
    assert caplog.messages.count(f'Timelapse {tid} encode refused: {reason}') == 1
    assert review_db.execute(text("SELECT state,abandoned_reason FROM timelapse_publications "
                                  "WHERE kind='encode'")).one() == ('abandoned', reason)


def test_completion_without_its_audit_receipt(encoder, review_db, caplog):
    assert encode(encoder)
    review_db.execute(text("DELETE FROM audit_logs WHERE action='timelapse_encode_complete'"))
    review_db.commit()
    for _ in range(2):
        assert not encode(encoder)
    tid = encoder[1]
    assert caplog.messages.count(f'Timelapse {tid} encode refused: publication_mismatch') == 1


@pytest.mark.postgresql
def test_postgres_recovery_explains_disabled_and_inactive_printer(pg_engine, monkeypatch, tmp_path, caplog):
    from modules.archives import timelapse_capture
    from tests.test_contracts.test_timelapse_content_audience import capture_plain

    factory = sessionmaker(bind=pg_engine)
    monkeypatch.setattr('core.db_compat.IS_SQLITE', False)
    monkeypatch.setattr('core.db_compat.IS_POSTGRES', True)
    monkeypatch.setattr(timelapse_capture, 'TIMELAPSE_DIR', tmp_path)
    monkeypatch.setattr(timelapse_capture, 'SessionLocal', factory)
    with factory() as db:
        tid = capture_plain(db, org=1)
        db.execute(text("UPDATE timelapses SET status='capturing' WHERE id=:id"), {'id': tid})
        db.execute(text("UPDATE printers SET is_active=TRUE,timelapse_enabled=FALSE WHERE id=77"))
        db.commit()
        for _ in range(2):
            timelapse_capture.finalize_stale_timelapses()
        db.execute(text("UPDATE printers SET is_active=FALSE WHERE id=77"))
        db.commit()
        for _ in range(2):
            timelapse_capture.finalize_stale_timelapses()
        assert db.execute(text("SELECT status FROM timelapses WHERE id=:id"), {'id': tid}).scalar_one() == 'capturing'
    for reason in ('timelapse_disabled', 'printer_inactive'):
        assert caplog.messages.count(f'Timelapse {tid} encode refused: {reason}') == 1
