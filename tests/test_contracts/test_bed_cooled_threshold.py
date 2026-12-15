from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from sqlalchemy import text

from tests.test_contracts.test_bambu_slot_count_and_bed import (
    both_databases, pg_review_db, pg_server, review_db, sqlite_review_db,
)


@both_databases
def test_bed_monitor_uses_the_saved_threshold(review_db, monkeypatch):
    from core.base import AlertType
    from core import printer_presence
    from modules.notifications import alert_dispatch

    engine = review_db.get_bind()
    # The reading must follow completion and still be fresh at the first poll.
    seen = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    ended = seen - timedelta(seconds=1)
    poll = seen + timedelta(seconds=30)
    monkeypatch.setattr(printer_presence, 'time', SimpleNamespace(time=seen.timestamp))
    monkeypatch.setattr(alert_dispatch, 'time', SimpleNamespace(time=poll.timestamp))
    monkeypatch.setattr(alert_dispatch, 'datetime', SimpleNamespace(now=lambda tz: poll.astimezone(tz)))
    # SQLite can hold legacy uppercase labels. PostgreSQL uses the native enum label.
    kind = 'BED_COOLED' if engine.dialect.name == 'sqlite' else 'bed_cooled'
    review_db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,threshold_value) VALUES "
                           "(3,'printer_error',45),(3,'bed_cooled',NULL),(1,:kind,55)"),
                      {'kind': kind})
    review_db.execute(text("INSERT INTO printers(id,name,bed_temp,last_seen) "
                           "VALUES(9000,'Cooling printer',50,:seen)"), {'seen': seen})
    attempt = review_db.execute(text("INSERT INTO print_jobs(printer_id,status,started_at,ended_at) "
                                     "VALUES(9000,'completed',:ended,:ended) RETURNING id"), {'ended': ended}).scalar_one()
    printer_presence.record_online_heartbeat(review_db, 9000, bed=printer_presence.bed_reading(50))
    review_db.commit()
    notify = Mock()
    monkeypatch.setattr(alert_dispatch, 'engine', engine)
    monkeypatch.setattr(alert_dispatch, 'dispatch_alert', notify)
    event = Mock()
    event.is_set.return_value = False
    event.wait.side_effect = [False]  # a second poll fails here instead of looping on the fixed clock
    monkeypatch.setattr(alert_dispatch, 'threading', SimpleNamespace(
        Thread=lambda *, target, **kwargs: SimpleNamespace(start=target), Event=lambda: event))
    alert_dispatch._start_bed_cooled_monitor(9000, 'Cooling printer', attempt)
    event.wait.assert_called_once_with(30)
    notify.assert_called_once()
    assert notify.call_args.kwargs['printer_id'] == 9000
    assert notify.call_args.kwargs['alert_type'] == AlertType.BED_COOLED
