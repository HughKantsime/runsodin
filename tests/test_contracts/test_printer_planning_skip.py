"""The printer list and detail explain the scheduler's heartbeat limit."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event, text

from core.printer_presence import is_online
from core.scheduler_settings import SKIP_OFFLINE_KEY, set_skip_offline_hours
from tests.test_contracts.test_printer_availability import client
from tests.test_contracts.test_scheduler_job_order import native_engine, pg_engine, review_db

pytestmark = pytest.mark.parametrize(
    "native_engine", ["sqlite", pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True
)


@pytest.fixture
def viewer(review_db):
    review_db.execute(text("UPDATE printers SET slot_count=4, shared=FALSE, gcode_state='IDLE', last_seen=:seen"),
                      {"seen": datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=100)})
    set_skip_offline_hours(review_db, 72)
    review_db.commit()
    return client(review_db, {"id": 1, "role": "viewer", "group_id": 1})


def test_one_limit_read_for_the_list_and_one_for_detail(review_db, viewer):
    reads = []
    engine = review_db.get_bind()

    def count(conn, cursor, statement, parameters, *args):
        values = parameters.values() if isinstance(parameters, dict) else parameters
        if "FROM system_config" in statement and SKIP_OFFLINE_KEY in values:
            reads.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        rows = viewer.get("/printers").json()
        assert {p["id"]: p["planning_skipped_hours"] for p in rows} == {9: 72, 10: 72}
        assert len(reads) == 1
        assert viewer.get("/printers/9").json()["planning_skipped_hours"] == 72
        assert len(reads) == 2
    finally:
        event.remove(engine, "before_cursor_execute", count)

    set_skip_offline_hours(review_db, 0)
    review_db.commit()
    assert [p["planning_skipped_hours"] for p in viewer.get("/printers").json()] == [None, None]
    assert viewer.get("/printers/9").json()["planning_skipped_hours"] is None


def test_heartbeat_and_plug_exceptions(review_db, viewer):
    now = datetime.now(timezone.utc)
    for age, plug, auto_on, expected in [
        (0, None, False, None), (10, None, False, None), (None, None, False, None),
        (100, "tasmota", True, None), (100, "tasmota", False, 72),
    ]:
        seen = None if age is None else now.replace(tzinfo=None) - timedelta(hours=age)
        review_db.execute(text("UPDATE printers SET last_seen=:seen, plug_type=:plug, plug_auto_on=:on_flag WHERE id=9"),
                          {"seen": seen, "plug": plug, "on_flag": auto_on})
        review_db.commit()
        rows = viewer.get("/printers").json()
        assert next(p for p in rows if p["id"] == 9)["planning_skipped_hours"] == expected
        for row in rows:
            online = is_online(row["gcode_state"], row["last_seen"], now)
            assert online == (row["id"] == 9 and age == 0)
            assert not online or row["planning_skipped_hours"] is None


def test_skip_reason_respects_printer_visibility(review_db, viewer):
    review_db.execute(text("UPDATE printers SET shared=TRUE WHERE id=9"))
    review_db.commit()
    outsider = client(review_db, {"id": 5, "role": "viewer", "group_id": 2})
    assert {p["id"]: p["planning_skipped_hours"] for p in outsider.get("/printers").json()} == {9: 72}
    assert outsider.get("/printers/10").status_code == 404
