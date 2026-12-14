import threading
from unittest.mock import Mock

from sqlalchemy import text

from tests.test_contracts.test_bambu_slot_count_and_bed import (
    both_databases, pg_review_db, pg_server, review_db, sqlite_review_db,
)


@both_databases
def test_bed_monitor_uses_the_saved_threshold(review_db, monkeypatch):
    from core.base import AlertType
    from core.printer_presence import bed_reading, record_online_heartbeat
    from modules.notifications import alert_dispatch

    engine = review_db.get_bind()
    # SQLite can hold legacy uppercase labels. PostgreSQL uses the native enum label.
    kind = 'BED_COOLED' if engine.dialect.name == 'sqlite' else 'bed_cooled'
    review_db.execute(text("INSERT INTO alert_preferences(user_id,alert_type,threshold_value) VALUES "
                           "(3,'printer_error',45),(3,'bed_cooled',NULL),(1,:kind,55)"),
                      {'kind': kind})
    review_db.execute(text("INSERT INTO printers(id,name,bed_temp,last_seen) "
                           "VALUES(9000,'Cooling printer',50,CURRENT_TIMESTAMP)"))
    attempt = review_db.execute(text("INSERT INTO print_jobs(printer_id,status,started_at,ended_at) "
                                     "VALUES(9000,'completed',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP) RETURNING id")).scalar_one()
    record_online_heartbeat(review_db, 9000, bed=bed_reading(50))
    review_db.commit()
    notify = Mock()
    monkeypatch.setattr(alert_dispatch, 'engine', engine)
    monkeypatch.setattr(alert_dispatch, 'dispatch_alert', notify)
    monkeypatch.setattr(threading.Thread, 'start', threading.Thread.run)
    monkeypatch.setattr(threading.Event, 'wait', lambda event, seconds: False)
    alert_dispatch._start_bed_cooled_monitor(9000, 'Cooling printer', attempt)
    notify.assert_called_once()
    assert notify.call_args.kwargs['printer_id'] == 9000
    assert notify.call_args.kwargs['alert_type'] == AlertType.BED_COOLED
