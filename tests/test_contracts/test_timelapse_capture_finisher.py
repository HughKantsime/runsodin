"""B256 daemon passes with real sessions, locks and journals, synthetic camera and codec."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event, current_thread
from types import SimpleNamespace

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.orm import sessionmaker

from core.timelapse_media_lock import MediaGuardBusy, acquire_work_guard
from core.timelapse_publication_recovery import publications
from tests.test_contracts.test_timelapse_frame_publication import frame_writer, owned_runtime, review_db
from tests.test_contracts.test_timelapse_work_lock import state, synthetic_worker, ticket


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
        finisher.join(timeout=10)
        assert not finisher.is_alive()


def test_end_pass_returns_and_other_printer_saves_two_frames_during_encode(capture, review_db, monkeypatch):
    writer, a, root = capture
    b = ticket(writer, review_db, 78, 445)
    active = {(77, 444): a}
    entered, release = Event(), Event()
    finisher = writer._Finisher()

    def slow_codec(fd, deadline):
        assert current_thread() is finisher
        entered.set()
        assert release.wait(10)

    synthetic_worker(monkeypatch, root, slow_codec)
    with ThreadPoolExecutor(max_workers=1) as loop, running(finisher, release):
        # A bounded pass must return even though the codec cannot finish yet.
        loop.submit(writer._capture_pass, active, 1, finisher).result(timeout=3)
        assert entered.wait(5)
        assert finisher.daemon and finisher.name == 'timelapse-finisher'
        assert (77, 444) not in active
        review_db.execute(text("UPDATE printers SET gcode_state='RUNNING' WHERE id=78"))
        review_db.commit()
        for tick in (2, 3):
            loop.submit(writer._capture_pass, active, tick, finisher).result(timeout=3)
        with pytest.raises(MediaGuardBusy):
            acquire_work_guard(root, a.timelapse_id)
        assert state(writer, a.timelapse_id)[1]['status'] == 'encoding'
        with writer.SessionLocal() as db:
            frames = db.scalars(select(publications.c.destination_path).where(
                publications.c.source_nonce == b.nonce, publications.c.kind == 'frame',
                publications.c.state == 'complete')).all()
        assert len(set(frames)) == 2
        assert all((root / path).is_file() for path in frames)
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
        assert release.wait(10)

    synthetic_worker(monkeypatch, root, slow_codec)
    writer._capture_pass({(77, 444): a}, 10, finisher)
    assert not finisher.enqueue_encode(77, a)
    assert not finisher.enqueue_sweep()
    with running(finisher, release):
        assert entered.wait(5)
        assert not finisher.enqueue_encode(77, a)
        assert not finisher.enqueue_sweep()
        assert events == [('encode', finisher)]
    assert events == [('encode', finisher), ('sweep', 'ready', finisher)]


def test_running_sweep_drops_ten_requests_even_during_its_own_encode(capture, review_db, monkeypatch):
    writer, a, root = capture
    finisher = writer._Finisher()
    entered, release = Event(), Event()
    events = []
    observe_sweeps(review_db.get_bind(), a.timelapse_id, events)

    def slow_codec(fd, deadline):
        entered.set()
        assert release.wait(10)

    synthetic_worker(monkeypatch, root, slow_codec)
    with running(finisher, release):
        assert finisher.enqueue_sweep()
        assert entered.wait(5)
        for _ in range(10):
            assert not finisher.enqueue_sweep()
    assert events == [('sweep', 'capturing', finisher)]
    assert state(writer, a.timelapse_id)[1]['status'] == 'ready'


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
