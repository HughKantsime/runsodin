"""B256 daemon passes with real sessions, locks and journals, synthetic camera and codec."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import threading
from threading import Event, current_thread
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.orm import sessionmaker

from core.db_compat import sql
from core.timelapse_media_lock import MediaGuardBusy, acquire_work_guard
from core.timelapse_publication_recovery import publications
from tests.test_contracts.test_timelapse_frame_publication import frame_writer, owned_runtime, review_db
from tests.test_contracts.test_timelapse_work_lock import fresh_diagnostics, state, synthetic_worker, ticket


WAIT = 60  # Deadlock guard only. Events order the passes and the codec.


@pytest.fixture
def capture(frame_writer, review_db, monkeypatch):
    writer, tid, root, nonce = frame_writer
    engine = review_db.get_bind()
    monkeypatch.setattr(writer, 'SessionLocal', sessionmaker(bind=engine))
    for _ in range(2):
        assert writer.capture_frame(77, tid, nonce=nonce, job_id=444)
    review_db.execute(text("UPDATE jobs SET status='completed' WHERE id=444"))
    review_db.commit()
    return writer, writer.CaptureTicket(tid, nonce, 444), root


@contextmanager
def running(finisher, release):
    finisher.start()
    try:
        yield
    finally:
        release.set()
        finisher.stop()
        finisher.join(timeout=WAIT)
        assert not finisher.is_alive()


def block_codec(monkeypatch, root):
    entered, release = Event(), Event()
    calls = []

    def slow_codec(fd, deadline):
        calls.append(current_thread())
        entered.set()
        assert release.wait(WAIT)

    synthetic_worker(monkeypatch, root, slow_codec)
    return entered, release, calls


def check_frames(writer, root, ticket, count):
    with writer.SessionLocal() as db:
        frames = db.scalars(select(publications.c.destination_path).where(
            publications.c.source_nonce == ticket.nonce, publications.c.kind == 'frame',
            publications.c.state == 'complete')).all()
    assert len(set(frames)) == count
    assert all((root / path).is_file() for path in frames)


def test_end_pass_returns_and_other_printer_saves_two_frames_during_encode(capture, review_db, monkeypatch):
    writer, a, root = capture
    b = ticket(writer, review_db, 78, 445)
    active = {(77, 444): a}
    entered, release, calls = block_codec(monkeypatch, root)
    finisher = writer._Finisher()
    with ThreadPoolExecutor(max_workers=1) as loop, running(finisher, release):
        # A bounded pass must return even though the codec cannot finish yet.
        loop.submit(writer._capture_pass, active, 1, finisher).result(timeout=WAIT)
        assert entered.wait(WAIT)
        assert calls == [finisher]
        assert finisher.daemon and finisher.name == 'timelapse-finisher'
        assert (77, 444) not in active
        review_db.execute(text("UPDATE printers SET gcode_state='RUNNING' WHERE id=78"))
        review_db.commit()
        for tick in (2, 3):
            loop.submit(writer._capture_pass, active, tick, finisher).result(timeout=WAIT)
        with pytest.raises(MediaGuardBusy):
            acquire_work_guard(root, a.timelapse_id)
        assert state(writer, a.timelapse_id)[1]['status'] == 'encoding'
        check_frames(writer, root, b, 2)
    assert state(writer, a.timelapse_id)[1]['status'] == 'ready'


def observe_sweeps(engine, tid, events):
    # Observe the real recovery scan and the committed recording state when it starts.
    @event.listens_for(engine, 'before_execute')
    def scan(conn, statement, multiparams, params, execution_options):
        columns = list(getattr(statement, 'selected_columns', ()))
        if len(columns) == 1 and columns[0] is publications.c.operation_id:
            status = conn.exec_driver_sql('SELECT status FROM timelapses WHERE id=?', (tid,)).scalar_one()
            events.append(('sweep', status, current_thread()))


def test_duplicate_end_and_tick_ten_sweep_run_in_order(capture, review_db, monkeypatch):
    writer, a, root = capture
    finisher = writer._Finisher()
    entered, release = Event(), Event()
    events = []
    observe_sweeps(review_db.get_bind(), a.timelapse_id, events)

    def slow_codec(fd, deadline):
        events.append(('encode', current_thread()))
        entered.set()
        assert release.wait(WAIT)

    synthetic_worker(monkeypatch, root, slow_codec)
    writer._capture_pass({(77, 444): a}, 10, finisher)
    assert not finisher.enqueue_encode(77, a)
    assert not finisher.enqueue_sweep()
    with running(finisher, release):
        assert entered.wait(WAIT)
        assert not finisher.enqueue_encode(77, a)
        assert not finisher.enqueue_sweep()
        assert events == [('encode', finisher)]
    assert events == [('encode', finisher), ('sweep', 'ready', finisher)]


def test_running_sweep_drops_ten_requests_even_during_its_own_encode(capture, review_db, monkeypatch):
    writer, a, root = capture
    finisher = writer._Finisher()
    entered, release, calls = block_codec(monkeypatch, root)
    events = []
    observe_sweeps(review_db.get_bind(), a.timelapse_id, events)

    with running(finisher, release):
        assert finisher.enqueue_sweep()
        assert entered.wait(WAIT)
        for _ in range(10):
            assert not finisher.enqueue_sweep()
    assert calls == [finisher]
    assert events == [('sweep', 'capturing', finisher)]
    assert state(writer, a.timelapse_id)[1]['status'] == 'ready'


def test_paused_print_resumes_before_queued_encode(capture, review_db, monkeypatch, caplog):
    writer, a, root = capture
    b = ticket(writer, review_db, 78, 445)
    # Only overdue captures log the normal job_not_terminal refusal.
    review_db.execute(text(f"UPDATE timelapses SET created_at={sql.now_offset('-4 days')} WHERE id=:id"),
                      {'id': b.timelapse_id})
    active = {}
    finisher = writer._Finisher()
    entered, release, calls = block_codec(monkeypatch, root)

    def poll(tick, status):
        review_db.execute(text("UPDATE printers SET gcode_state=:state WHERE id=78"), {'state': status})
        review_db.commit()
        writer._capture_pass(active, tick, finisher)

    with running(finisher, release):
        poll(1, 'RUNNING')
        assert active[78, 445] == b
        assert finisher.enqueue_encode(77, a)
        assert entered.wait(WAIT)
        poll(2, 'PAUSED')
        assert (78, 445) not in active
        assert not finisher.enqueue_encode(78, b)
        poll(3, 'RUNNING')
        assert active[78, 445] == b
        check_frames(writer, root, b, 2)

    assert calls == [finisher]
    assert caplog.messages == [f'Timelapse {b.timelapse_id} encode refused: job_not_terminal']
    assert review_db.execute(text("SELECT status FROM timelapses WHERE id=:id"),
                             {'id': b.timelapse_id}).scalar_one() == 'capturing'
    poll(4, 'RUNNING')
    assert active[78, 445] == b
    check_frames(writer, root, b, 3)


def test_queued_encode_after_sweep_is_quiet(capture, monkeypatch, caplog):
    writer, a, root = capture
    finisher = writer._Finisher()
    entered, release, calls = block_codec(monkeypatch, root)
    encode = Mock(wraps=writer.encode_timelapse)
    monkeypatch.setattr(writer, 'encode_timelapse', encode)
    with running(finisher, release):
        assert finisher.enqueue_sweep()
        assert entered.wait(WAIT)
        assert finisher.enqueue_encode(77, a)
    assert encode.call_args_list == [call(a.timelapse_id, printer_id=77, nonce=a.nonce, job_id=444)] * 2
    assert calls == [finisher]
    assert not caplog.messages
    assert state(writer, a.timelapse_id)[1]['status'] == 'ready'


def test_next_pass_restarts_dead_finisher_with_pending_jobs(capture, review_db, monkeypatch, caplog):
    writer, a, root = capture
    finisher = writer._Finisher()
    entered, release, calls = block_codec(monkeypatch, root)
    encode = Mock(wraps=writer.encode_timelapse)
    monkeypatch.setattr(writer, 'encode_timelapse', encode)
    events = []
    observe_sweeps(review_db.get_bind(), a.timelapse_id, events)
    crash = Event()
    failures = []
    run = writer._Finisher.run

    class WorkerExit(BaseException):
        pass

    class StopLoop(BaseException):
        pass

    def crash_once(worker):
        if worker is finisher:
            assert crash.wait(WAIT)
            raise WorkerExit()
        run(worker)

    def between_passes(seconds):
        if crash.is_set():
            raise StopLoop()
        crash.set()
        finisher.join(timeout=WAIT)
        assert not finisher.is_alive()
        assert failures == [WorkerExit]

    monkeypatch.setattr(threading, 'excepthook', lambda args: failures.append(args.exc_type))
    monkeypatch.setattr(writer._Finisher, 'run', crash_once)
    monkeypatch.setattr(writer, 'time', SimpleNamespace(sleep=between_passes))
    assert finisher.enqueue_encode(77, a)
    finisher.start()
    try:
        with pytest.raises(StopLoop):
            writer._capture_loop(finisher)
        assert entered.wait(WAIT)
        replacement, = calls
        assert replacement is not finisher
        assert not replacement.enqueue_encode(77, a)
        assert not replacement.enqueue_sweep()  # Queued by tick zero before the crash.
    finally:
        crash.set()
        release.set()
        finisher.stop()
        for worker in calls:
            worker.join(timeout=WAIT)
            assert not worker.is_alive()
    assert calls == [replacement]
    encode.assert_called_once_with(a.timelapse_id, printer_id=77, nonce=a.nonce, job_id=444)
    assert events == [('sweep', 'ready', replacement)]
    assert caplog.messages == ['The timelapse finisher stopped; starting it again']


def test_raised_job_warns_once_and_next_job_runs(capture, monkeypatch, caplog):
    writer, a, root = capture
    finisher = writer._Finisher()
    synthetic_worker(monkeypatch, root, lambda fd, deadline: None)
    # A malformed ticket raises on dispatch, outside the encoder's own refusal handling.
    assert finisher.enqueue_encode(78, SimpleNamespace(timelapse_id=999))
    assert finisher.enqueue_encode(77, a)
    with running(finisher, Event()):
        pass
    assert caplog.messages == ['Could not finish a timelapse task']
    assert state(writer, a.timelapse_id)[1]['status'] == 'ready'
