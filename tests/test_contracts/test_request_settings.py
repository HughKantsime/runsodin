"""A shared settings read must give the same results as each reader's own query."""
import json
from datetime import datetime, timezone

import pytest
from fastapi import Depends
from sqlalchemy import event, text

from core import attended_hours, farm_time, printer_display_facts as facts, printer_live_values as live
from core import printer_maintenance, scheduler_settings
from core.db import get_db
from core.models import SystemConfig
from core.rbac import require_role
from core.request_settings import read_settings
from modules.jobs import real_print_times, scheduler_job_order as ordering
from modules.printers import moonraker_controls as controls, routes_crud, support_levels
from modules.printers.models import Printer
from modules.printers.plate_clear import plate_clear_states
from modules.printers.schemas import PrinterResponse
from tests.test_contracts.test_api_token_delegation_behavior import token_client
from tests.test_contracts.test_education_classes_migration import native_engine, pg_engine
from tests.test_contracts.test_education_review_workflow import review_session
from tests.test_contracts.test_spool_slot_prevention import USER, review_db

NOW = datetime(2026, 12, 21, 12)
HOURS = {"enabled": True, "weekly": {"mon": [["09:00", "17:00"]]}}
HOLD = {"state": "hold", "note": "Inspection"}
PENDING = dict(action="pause", automatic=False, awaiting_reply=False, sent_at="2026-12-21T12:00:00Z",
               deadline_at="2099-01-01T00:00:00Z", job_id=None, print_job_id=None, print_attempt_uid=None,
               actor_user_id=3, actor_token_id=None)


def store(db, key, raw):
    db.execute(text("INSERT INTO system_config(key,value) VALUES(:key,:value)"), {"key": key, "value": raw})
    db.commit()


@pytest.fixture(params=["present", "absent", "malformed"])
def compare(review_db, request):
    db = review_db
    # No reader should have to decode even one unrelated setting.
    store(db, "unrelated", "{")

    def check(key, value, read, *, raises=False):
        raw = json.dumps(value) if request.param == "present" else "{"
        if request.param != "absent":
            store(db, key, raw)

        def result(**kwargs):
            if raises and request.param == "malformed":
                with pytest.raises(json.JSONDecodeError):
                    read(**kwargs)
                return None
            return read(**kwargs)

        expected = result()
        # Invalid controls are deleted and audited on read. Restore the same input.
        if key == controls._key(9) and request.param == "malformed":
            store(db, key, raw)
        settings = read_settings(db, [key, "unrelated"])
        assert settings.get(key) == (None if request.param == "absent" else raw)
        assert result(settings=settings) == expected
        return expected

    return check


def test_live_values(review_db, compare):
    printer = review_db.get(Printer, 9)
    snapshot = dict.fromkeys(live.LIVE_FIELDS)
    snapshot.update(progress=41, telemetry_at="2026-12-21T12:00:00Z", printer_created_at=str(printer.created_at))

    def read(**kwargs):
        row = Printer(id=9, created_at=printer.created_at)
        live.enrich_live_values(review_db, [row], USER, **kwargs)
        return row.telemetry_at, [getattr(row, field) for field in live.LIVE_FIELDS.values()]

    compare(live.cache_key(9), snapshot, read)


def test_controls(review_db, compare):
    def read(**kwargs):
        row = Printer(id=9, api_type="moonraker")
        controls.enrich_controls(review_db, [row], **kwargs)
        return row.pending_control

    compare(controls._key(9), PENDING, read)


def test_response_opt_ins(review_db, compare):
    def read(**kwargs):
        row = Printer(id=9, api_type="elegoo_cc2", name="Test")
        support_levels.enrich_response_opt_ins(review_db, [row], **kwargs)
        return row.experimental_actions_enabled, row.experimental_send_jobs

    compare(support_levels.CONFIG_KEY, {"9": dict(api_type="elegoo_cc2", name="Test", enabled=True, send_jobs=True)}, read)


def test_maintenance(review_db, compare):
    def read(**kwargs):
        row = Printer(id=9)
        printer_maintenance.enrich_maintenance(review_db, [row], **kwargs)
        return row.maintenance

    compare(printer_maintenance.maintenance_key(9), HOLD, read, raises=True)


def test_display_facts(review_db, compare):
    printer = review_db.get(Printer, 9)
    reading = {"value": 27, "at": datetime.now(timezone.utc).timestamp()}
    compare(facts.cache_key(9), dict(printer_created_at=str(printer.created_at), facts={"chamber_temp": reading}),
            lambda **kw: facts.read_facts(review_db, [printer], **kw))


def confirmation(db):
    created = db.scalar(text("SELECT created_at FROM printers WHERE id=9"))
    return dict(printer_created_at=str(created), org_id=1, at="2026-12-21T12:00:00Z")


def test_stored_plate_clear_times(review_db, compare):
    compare(facts.plate_clear_key(9), confirmation(review_db),
            lambda **kw: facts.stored_plate_clear_times(review_db, [9], USER, **kw))


def maintenance_case(db):
    def read(**kw):
        row = Printer(id=9)
        printer_maintenance.enrich_maintenance(db, [row], **kw)
        return row.maintenance

    return printer_maintenance.maintenance_key(9), HOLD, read, HOLD


def display_facts_case(db):
    printer = db.get(Printer, 9)
    reading = {"value": 27, "at": datetime.now(timezone.utc).timestamp()}
    value = dict(printer_created_at=str(printer.created_at), facts={"chamber_temp": reading})
    return facts.cache_key(9), value, lambda **kw: facts.read_facts(db, [printer], **kw), {9: {"chamber_temp": 27}}


def plate_clear_case(db):
    value = confirmation(db)
    return (facts.plate_clear_key(9), value, lambda **kw: facts.stored_plate_clear_times(db, [9], USER, **kw),
            {9: value["at"]})


def opt_ins_case(db):
    value = {"9": dict(api_type="elegoo_cc2", name="Test", enabled=True, send_jobs=True)}
    return support_levels.CONFIG_KEY, value, lambda **kw: support_levels._read_store(db, **kw), value


def blackout_case(db):
    value = dict(start="11:00", end="13:00", timezone="UTC")
    return (scheduler_settings.BLACKOUT_KEY, value, lambda **kw: scheduler_settings.read_blackout_config(db, **kw),
            ("11:00", "13:00", "UTC"))


JSON_CASES = [maintenance_case, display_facts_case, plate_clear_case, opt_ins_case, blackout_case]


@pytest.mark.parametrize("case", JSON_CASES)
def test_double_encoded_setting(review_db, case):
    key, value, read, expected = case(review_db)
    store(review_db, key, json.dumps(json.dumps(value)))
    assert read(settings=read_settings(review_db, [key])) == expected


@pytest.mark.parametrize("native_engine", [pytest.param("postgresql", marks=pytest.mark.postgresql)], indirect=True)
def test_postgresql_plain_and_double_encoded_settings(native_engine):
    with review_session(native_engine) as db:
        for case in JSON_CASES:
            key, value, read, expected = case(db)
            row = SystemConfig(key=key, value=value)
            db.add(row)
            for document in (value, json.dumps(value)):
                row.value = document
                db.flush()
                assert read(settings=read_settings(db, [key])) == read() == expected


def test_plate_clear_states_through_job_order(review_db, compare):
    review_db.execute(text("INSERT INTO jobs(id,item_name,printer_id,charged_to_org_id,status,priority,quantity,duration_hours) "
                           "VALUES(:id,'Box',9,1,'waiting_plate_clear',1,1,:hours)"),
                      [{"id": 801, "hours": 3}, {"id": 802, "hours": 1}])
    review_db.commit()
    printer = review_db.get(Printer, 9)
    compare(ordering.KEY, "shortest_first",
            lambda **kw: plate_clear_states(review_db, [printer], USER, now=NOW, **kw), raises=True)


def test_preview_loads_maintenance_on_fresh_printers(review_db, monkeypatch):
    monkeypatch.setenv("AUTO_DISPATCH", "true")
    store(review_db, scheduler_settings.BLACKOUT_KEY, json.dumps(dict(start="00:00", end="00:00")))
    store(review_db, printer_maintenance.maintenance_key(9), json.dumps(HOLD))
    review_db.execute(text("UPDATE printers SET wait_for_plate_clear=TRUE WHERE id=9"))
    review_db.execute(text("INSERT INTO jobs(id,item_name,printer_id,status,actual_end) "
                           "VALUES(801,'Box',9,'completed',:now)"), {"now": NOW})
    review_db.commit()

    def read(**kw):
        printer = review_db.get(Printer, 9)
        assert not hasattr(printer, "maintenance")
        states = plate_clear_states(review_db, [printer], USER, now=NOW, **kw)
        assert printer.maintenance == HOLD
        review_db.expunge(printer)
        return states

    settings = read_settings(review_db, [scheduler_settings.BLACKOUT_KEY, printer_maintenance.maintenance_key(9)])
    assert read() == read(settings=settings)


def test_get_job_order(review_db, compare):
    compare(ordering.KEY, "shortest_first", lambda **kw: ordering.get_job_order(review_db, **kw), raises=True)


def test_load_job_order(review_db, compare, pro_license):
    def read(**kw):
        order = ordering.load_job_order(review_db, NOW, mode="attended_finish", printer_ids=[9], **kw)
        return order.mode, order.print_plan, order.standing(NOW, 1, 5) if order.standing else None

    compare(attended_hours.ATTENDED_HOURS_KEY, HOURS, read, raises=True)


def test_real_print_times(review_db, compare, pro_license):
    compare(real_print_times.KEY, True, lambda **kw: real_print_times.load(review_db, [9], history={}, **kw))


def test_quiet_hours(review_db, compare):
    compare(scheduler_settings.BLACKOUT_KEY, dict(start="11:00", end="13:00", timezone="UTC"),
            lambda **kw: scheduler_settings.is_in_quiet_hours(review_db, NOW, **kw), raises=True)


def test_attended_hours(review_db, compare):
    compare(attended_hours.ATTENDED_HOURS_KEY, HOURS,
            lambda **kw: attended_hours.get_attended_hours(review_db, now=NOW, **kw), raises=True)


def test_farm_zone_source(review_db, compare):
    compare(farm_time.FARM_TIMEZONE_KEY, "America/New_York",
            lambda **kw: farm_time.farm_zone_source(review_db, **kw), raises=True)


def test_attendance_readers_decode_only_their_own_settings(review_db):
    # The JSON column can contain a legacy string holding the hours document.
    store(review_db, attended_hours.ATTENDED_HOURS_KEY, json.dumps(json.dumps(HOURS)))
    store(review_db, farm_time.FARM_TIMEZONE_KEY, "{")
    settings = read_settings(review_db, attended_hours.attendance_setting_keys())
    hours = attended_hours.get_attended_hours(review_db, now=NOW, settings=settings)
    assert hours == attended_hours.get_attended_hours(review_db, now=NOW)
    assert hours["enabled"]
    with pytest.raises(json.JSONDecodeError):
        farm_time.farm_zone_source(review_db, settings=settings)


def test_printer_list_matches_original_response(review_db, token_client):
    client, issue = token_client
    client.app.include_router(routes_crud.router, prefix="/api")
    review_db.execute(text("UPDATE printers SET slot_count=4,tags='[]',timelapse_enabled=FALSE,shared=FALSE,display_order=1"))
    review_db.execute(text("""UPDATE printers SET api_type='moonraker',tags='["lab"]',display_order=0 WHERE id=10"""))
    store(review_db, controls._key(10), json.dumps(PENDING))
    store(review_db, printer_maintenance.maintenance_key(9), json.dumps(HOLD))
    store(review_db, facts.plate_clear_key(9), json.dumps(confirmation(review_db)))

    @client.app.get("/before", response_model=list[PrinterResponse])
    def before(tag: str | None = None, current_user=Depends(require_role("viewer")), db=Depends(get_db)):
        # 0092643b9 list_printers, using the original independent reads in a separate request.
        query = facts.visible_printer_list_query(db, current_user)
        printers = query.order_by(Printer.display_order, Printer.id).all()
        if tag:
            printers = [p for p in printers if p.tags and tag in p.tags]
        live.enrich_live_values(db, printers, current_user)
        controls.enrich_controls(db, printers)
        support_levels.enrich_response_opt_ins(db, printers)
        rows = routes_crud.enrich_catalogue_slots(db, routes_crud.name_printers(db, printers, current_user), current_user)
        printer_maintenance.enrich_maintenance(db, rows)
        return routes_crud.enrich_printers(facts.enrich_printer_facts(db, rows, current_user))

    headers = issue(["read"])
    queries = []
    settings_reads = []

    def record(conn, cursor, statement, parameters, *args):
        if "FROM printers" in statement and "system_config" in statement:
            queries.append(statement)
        elif "FROM system_config" in statement:
            settings_reads.append(parameters)

    engine = review_db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        for suffix, ids in [("", [10, 9]), ("?tag=lab", [10])]:
            original = client.get("/before" + suffix, headers=headers)
            settings_reads.clear()
            response = client.get("/api/printers" + suffix, headers=headers)
            assert original.status_code == response.status_code == 200
            assert response.json() == original.json()
            assert [row["id"] for row in response.json()] == ids
            assert response.json()[0]["pending_control"]["action"] == "pause"
            keys, = settings_reads
            assert controls._key(10) in keys and controls._key(9) not in keys
            for key in (live.cache_key, facts.cache_key, facts.plate_clear_key, printer_maintenance.maintenance_key):
                assert key(10) in keys and (key(9) in keys) == (9 in ids)
            if not suffix:
                assert response.json()[1]["maintenance"]["state"] == "hold"
                assert response.json()[1]["plate_clear_confirmed_at"]
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert len(queries) == 4 and len(set(queries)) == 1
