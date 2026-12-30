"""A due report must be claimed durably before generation or delivery."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from modules.reporting import report_runner as runner
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine  # noqa: F401


pytestmark = pytest.mark.parametrize(
    "native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True
)


def seed(db, schedule_id=41, frequency="daily"):
    db.execute(text("""
        INSERT INTO report_schedules
            (id, name, report_type, frequency, recipients, filters, is_active, next_run_at)
        VALUES (:id, :name, 'job_summary', :frequency, '["ops@example.test"]', NULL,
                TRUE, '2000-01-01 08:00:00.123400+00:00')
    """), {"id": schedule_id, "name": f"Jobs {schedule_id}", "frequency": frequency})
    db.commit()


def timing(db):
    return db.execute(text("SELECT last_run_at, next_run_at FROM report_schedules WHERE id=41")).one()


@pytest.fixture
def reports(native_engine, pro_license, monkeypatch):
    from core.schema import bootstrap_database
    bootstrap_database(native_engine)
    generate = Mock(return_value="<p>Jobs</p>")
    send = Mock(return_value=True)
    monkeypatch.setattr(runner, "get_smtp_config", lambda session: {"enabled": True})
    monkeypatch.setitem(runner.GENERATORS, "job_summary", generate)
    monkeypatch.setattr(runner, "send_report_email", send)
    with Session(native_engine) as db:
        yield db, generate, send


def test_refused_write_waits_for_release(reports):
    db, generate, send = reports
    seed(db)
    before = timing(db)
    # Reject the timing update in the database, leaving reads available.
    db.execute(text("CREATE UNIQUE INDEX refuse_claim ON report_schedules(name) WHERE last_run_at IS NOT NULL"))
    db.execute(text("""
        INSERT INTO report_schedules (name, report_type, recipients, is_active, last_run_at)
        VALUES ('Jobs 41', 'job_summary', '[]', FALSE, CURRENT_TIMESTAMP)
    """))
    db.commit()
    runner.process_due_reports(db)
    generate.assert_not_called()
    send.assert_not_called()
    assert timing(db) == before
    db.execute(text("DROP INDEX refuse_claim"))
    db.commit()
    runner.process_due_reports(db)
    runner.process_due_reports(db)
    generate.assert_called_once()
    send.assert_called_once()


def test_failed_commit_does_not_block_other_schedule(reports, monkeypatch):
    db, generate, send = reports
    seed(db)
    seed(db, 42)

    def configured(session):
        # Refuse the first commit after the due list was read. PostgreSQL
        # leaves this transaction unusable until the runner rolls it back.
        def refuse_first_commit(session):
            session.execute(text("UPDATE report_schedules SET name=NULL"))
        event.listen(session, "before_commit", refuse_first_commit, once=True)
        return {"enabled": True}

    monkeypatch.setattr(runner, "get_smtp_config", configured)
    runner.process_due_reports(db)
    generate.assert_called_once()
    send.assert_called_once()
    claimed = db.execute(text("SELECT name FROM report_schedules WHERE last_run_at IS NOT NULL")).scalar_one()
    assert send.call_args.args[2].endswith(claimed)


def test_two_runners_read_same_due_time(reports, monkeypatch):
    db, generate, send = reports
    seed(db)
    engine = db.get_bind()
    ready = Barrier(2)

    def configured(session):
        ready.wait(timeout=10)
        return {"enabled": True}

    def poll():
        with Session(engine) as session:
            runner.process_due_reports(session)

    monkeypatch.setattr(runner, "get_smtp_config", configured)
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(poll) for _ in range(2)]
        for attempt in attempts:
            attempt.result(timeout=15)
    generate.assert_called_once()
    send.assert_called_once()


@pytest.mark.parametrize("edit", [
    "next_run_at='2000-01-02 08:00:00+00:00'",
    "is_active=FALSE",
    """recipients='["new@example.test"]'""",
])
def test_edit_after_read_wins(reports, monkeypatch, edit):
    db, generate, send = reports
    seed(db)

    def configured(session):
        with session.get_bind().begin() as editor:
            editor.execute(text(f"UPDATE report_schedules SET {edit} WHERE id=41"))
        return {"enabled": True}

    monkeypatch.setattr(runner, "get_smtp_config", configured)
    runner.process_due_reports(db)
    generate.assert_not_called()
    send.assert_not_called()
    assert timing(db).last_run_at is None


@pytest.mark.parametrize("failure", ["generation", "delivery"])
def test_failed_attempt_is_logged_and_not_repeated(reports, caplog, failure):
    db, generate, send = reports
    seed(db)
    if failure == "generation":
        generate.side_effect = ValueError("private details")
    else:
        send.return_value = False
    runner.process_due_reports(db)
    runner.process_due_reports(db)
    generate.assert_called_once()
    assert send.call_count == int(failure == "delivery")
    assert timing(db).last_run_at is not None
    assert any(r.levelname == "ERROR" and "schedule 41" in r.getMessage() for r in caplog.records)
    assert "private details" not in caplog.text


@pytest.mark.parametrize("frequency,days", [("daily", 1), ("weekly", 7), ("monthly", 30)])
def test_timing_committed_before_generation(reports, frequency, days):
    db, generate, send = reports
    seed(db, frequency=frequency)
    observed = []

    def render(session, filters):
        with Session(session.get_bind()) as other:
            observed.append(timing(other))
        return "<p>Jobs</p>"

    generate.side_effect = render
    runner.process_due_reports(db)
    send.assert_called_once()
    last, following = timing(db)
    last = datetime.fromisoformat(str(last))
    expected = (last + timedelta(days=days)).replace(hour=8, minute=0, second=0, microsecond=0)
    assert datetime.fromisoformat(str(following)) == expected
    assert observed == [timing(db)]
